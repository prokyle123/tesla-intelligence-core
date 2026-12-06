"""Small cross-platform CUDA driver adapter for the thermal objective."""
from contextlib import suppress
import ctypes as c
import os
from pathlib import Path
import time

import numpy as np

ptr, u32, u64, size = c.c_void_p, c.c_uint32, c.c_uint64, c.c_size_t


def checked(library, name, types, *args):
    fn=getattr(library,name)
    fn.argtypes=types
    fn.restype=c.c_int
    error=fn(*args)
    if error:
        raise RuntimeError(f'{name} returned {error}')


def build_ptx(source):
    """Compile virtual architecture 5.2, so the driver JIT can also run it on newer cards."""
    if os.name=='nt':
        root=Path(os.environ['CUDA_PATH'])/'bin'
        with os.add_dll_directory(str(root)):
            compiler=next(root.glob('nvrtc64_*_0.dll'))
            runtime=c.CDLL(str(compiler))
            return _compile(runtime,source)
    return _compile(c.CDLL('libnvrtc.so'),source)


def _compile(runtime, source):
    prog=ptr()
    checked(runtime,'nvrtcCreateProgram',[c.POINTER(ptr),c.c_char_p,c.c_char_p,c.c_int,ptr,ptr],
            c.byref(prog),source,b'ghost_native_search.cu',0,None,None)
    opt=(c.c_char_p*1)(b'--gpu-architecture=compute_52')
    try:
        try:
            checked(runtime,'nvrtcCompileProgram',[ptr,c.c_int,c.POINTER(c.c_char_p)],prog,len(opt),opt)
        except RuntimeError:
            n=size()
            checked(runtime,'nvrtcGetProgramLogSize',[ptr,c.POINTER(size)],prog,c.byref(n))
            log=c.create_string_buffer(n.value)
            checked(runtime,'nvrtcGetProgramLog',[ptr,ptr],prog,log)
            raise RuntimeError(log.value.decode(errors='replace'))
        n=size()
        checked(runtime,'nvrtcGetPTXSize',[ptr,c.POINTER(size)],prog,c.byref(n))
        output=c.create_string_buffer(n.value)
        checked(runtime,'nvrtcGetPTX',[ptr,ptr],prog,output)
        return output.raw
    finally:
        checked(runtime,'nvrtcDestroyProgram',[c.POINTER(ptr)],c.byref(prog))


class Workspace:
    def call(self,name,types,*args):
        return checked(self.driver,name,types,*args)

    def __init__(self, ptx, dataset, capacity, device=0, lanes=2):
        start=time.perf_counter()
        self.driver=c.WinDLL('nvcuda.dll') if os.name=='nt' else c.CDLL('libcuda.so.1')
        self.context,self.module,self.kernel=ptr(),ptr(),ptr()
        self.streams=[]
        self.pinned=[]
        self.datasets=[]
        self.steps=len(dataset)
        self.capacity=capacity
        self.bytes=dataset.nbytes+lanes*capacity*(4+2)*8
        if self.bytes>48*1024*1024 or not 1<=lanes<=2:
            raise ValueError('Native search exceeds its GPU allocation ceiling')
        if dataset.ndim!=2 or dataset.shape[1]!=7 or dataset.dtype!=np.float64 or not dataset.flags.c_contiguous:
            raise ValueError('Invalid resident trajectory shape')
        try:
            self.call('cuInit',[u32],0)
            ordinal=c.c_int()
            self.call('cuDeviceGet',[c.POINTER(c.c_int),c.c_int],c.byref(ordinal),device)
            name= c.create_string_buffer(96)
            self.call('cuDeviceGetName',[ptr,c.c_int,c.c_int],name,len(name),ordinal)
            self.device=name.value.decode()
            self.call('cuCtxCreate_v2',[c.POINTER(ptr),u32,c.c_int],c.byref(self.context),0,ordinal)
            self.call('cuModuleLoadData',[c.POINTER(ptr),ptr],c.byref(self.module),c.create_string_buffer(ptx))
            self.call('cuModuleGetFunction',[c.POINTER(ptr),ptr,c.c_char_p],c.byref(self.kernel),self.module,b'trajectory_objective')
            self.occupancy=None
            with suppress(RuntimeError,AttributeError):
                blocks,threads=c.c_int(),c.c_int()
                self.call('cuOccupancyMaxActiveBlocksPerMultiprocessor',
                          [c.POINTER(c.c_int),ptr,c.c_int,size],c.byref(blocks),self.kernel,128,0)
                self.call('cuDeviceGetAttribute',[c.POINTER(c.c_int),c.c_int,c.c_int],c.byref(threads),39,ordinal)
                if threads.value:
                    self.occupancy=min(1.,128*blocks.value/threads.value)
            self.resident=self.alloc(dataset.nbytes)
            before=time.perf_counter()
            self.call('cuMemcpyHtoD_v2',[u64,ptr,size],self.resident,dataset.ctypes.data,dataset.nbytes)
            self.dataset_upload_s=time.perf_counter()-before
            for _ in range(lanes):
                stream=ptr()
                self.call('cuStreamCreate',[c.POINTER(ptr),u32],c.byref(stream),1)
                slot={'stream':stream}
                self.streams.append(slot)
                slot.update({
                    'parameters':self.alloc(capacity*32),'output':self.alloc(capacity*16),
                    'parameters_host':self.host_array(capacity,4),'output_host':self.host_array(capacity,2),
                })
                for key in ('upload_begin','upload_end','compute_end','download_end'):
                    event=ptr()
                    self.call('cuEventCreate',[c.POINTER(ptr),u32],c.byref(event),0)
                    slot[key]=event
        except Exception:
            self.close()
            raise
        self.startup_s=time.perf_counter()-start

    def alloc(self,n):
        address=u64()
        self.call('cuMemAlloc_v2',[c.POINTER(u64),size],c.byref(address),n)
        return address

    def host_array(self,rows,columns):
        address=ptr()
        self.call('cuMemHostAlloc',[c.POINTER(ptr),size,u32],c.byref(address),rows*columns*8,0)
        self.pinned.append(address)
        return np.ctypeslib.as_array(c.cast(address,c.POINTER(c.c_double)),shape=(rows*columns,)).reshape(rows,columns)

    def close(self):
        if self.context:
            with suppress(RuntimeError):
                self.call('cuCtxSynchronize',[])
            for pointer in self.pinned:
                with suppress(RuntimeError):
                    self.call('cuMemFreeHost',[ptr],pointer)
            self.pinned.clear()
            self.call('cuCtxDestroy_v2',[ptr],self.context)
            self.context=ptr()

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.close()

    def evaluate(self, blocks, dual):
        if not 1<=len(blocks)<=len(self.streams):
            raise ValueError('Too many parallel buffers')
        for block in blocks:
            if not 1<=len(block)<=self.capacity or block.shape!=(len(block),4):
                raise ValueError('Candidate chunk exceeds reusable capacity')
        start=time.perf_counter()
        for params,slot in zip(blocks,self.streams):
            n=len(params)
            stream=slot['stream']
            slot['parameters_host'][:n]=params
            self.call('cuEventRecord',[ptr,ptr],slot['upload_begin'],stream)
            self.call('cuMemcpyHtoDAsync_v2',[u64,ptr,size,ptr],slot['parameters'],
                      slot['parameters_host'].ctypes.data,n*32,stream)
            self.call('cuEventRecord',[ptr,ptr],slot['upload_end'],stream)
            args=(self.resident,slot['parameters'],slot['output'],u32(self.steps),u32(n),u32(dual))
            arguments=(ptr*len(args))(*(c.addressof(value) for value in args))
            self.call('cuLaunchKernel',[ptr,*([u32]*7),ptr,ptr,ptr],
                      self.kernel,(n+127)//128,1,1,128,1,1,0,stream,arguments,None)
            self.call('cuEventRecord',[ptr,ptr],slot['compute_end'],stream)
            self.call('cuMemcpyDtoHAsync_v2',[ptr,u64,size,ptr],slot['output_host'].ctypes.data,
                      slot['output'],n*16,stream)
            self.call('cuEventRecord',[ptr,ptr],slot['download_end'],stream)
        results=[]
        submitted=time.perf_counter()
        host_wait=0.
        totals={'upload_s':0.,'kernel_s':0.,'download_s':0.}
        for block,slot in zip(blocks,self.streams):
            waiting=time.perf_counter()
            self.call('cuEventSynchronize',[ptr],slot['download_end'])
            host_wait+=time.perf_counter()-waiting
            results.append(slot['output_host'][:len(block)].copy())
            phases=('upload_begin','upload_end','compute_end','download_end')
            for key,first,last in zip(totals,phases,phases[1:]):
                ms=c.c_float()
                self.call('cuEventElapsedTime',[c.POINTER(c.c_float),ptr,ptr],c.byref(ms),slot[first],slot[last])
                totals[key]+=ms.value/1000
        return results,{**totals,'wall_s':time.perf_counter()-start,
                        'submission_s':submitted-start,'host_wait_s':host_wait}
