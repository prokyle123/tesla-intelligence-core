"""Read-only hardware admission and a Maxwell-compatible CUDA trajectory kernel."""
from functools import lru_cache
from pathlib import Path
import array
import csv
import ctypes as c
from itertools import chain
import os
import shutil
import subprocess
import time

FIELDS=('name','pci.bus_id','uuid','compute_cap','driver_version','temperature.gpu','utilization.gpu',
        'memory.used','memory.total','power.draw','power.limit','clocks.current.graphics')
NUMERIC=('temperature_c','utilization_pct','used_mib','total_mib','power_w','power_limit_w','clock_mhz')
PTX=r"""
.version 5.0
.target sm_52
.address_size 64
.visible .entry paths(.param .u64 src,.param .u64 dst,.param .u32 n) {
  .reg .pred %p;
  .reg .b32 %r<8>;
  .reg .b64 %b<12>;
  .reg .f64 %f<6>;
  ld.param.u64 %b0,[src];
  ld.param.u64 %b1,[dst];
  ld.param.u32 %r0,[n];
  mov.u32 %r1,%ctaid.x;
  mov.u32 %r2,%ntid.x;
  mov.u32 %r3,%tid.x;
  mad.lo.u32 %r4,%r1,%r2,%r3;
  setp.ge.u32 %p,%r4,%r0;
  @%p bra EXIT;
  mul.wide.u32 %b2,%r4,784;
  add.u64 %b3,%b0,%b2;
  mul.wide.u32 %b4,%r4,384;
  add.u64 %b5,%b1,%b4;
  ld.global.f64 %f0,[%b3];
  ld.global.f64 %f1,[%b3+8];
  add.u64 %b6,%b3,16;
  add.u64 %b7,%b6,384;
  mov.u32 %r5,0;
LOOP:
  ld.global.f64 %f2,[%b6];
  ld.global.f64 %f3,[%b7];
  sub.rn.f64 %f4,%f0,%f2;
  mul.rn.f64 %f4,%f4,%f1;
  add.rn.f64 %f0,%f2,%f4;
  mul.rn.f64 %f3,%f3,0d3fd0000000000000;
  add.rn.f64 %f0,%f0,%f3;
  st.global.f64 [%b5],%f0;
  add.u64 %b5,%b5,8;
  add.u64 %b6,%b6,8;
  add.u64 %b7,%b7,8;
  add.u32 %r5,%r5,1;
  setp.lt.u32 %p,%r5,48;
  @%p bra LOOP;
EXIT:
  ret;
}
"""
ENDPOINT_PTX=r"""
.version 5.0
.target sm_52
.address_size 64
.visible .entry endpoints(.param .u64 src,.param .u64 dst,.param .u32 n) {
  .reg .pred %p;
  .reg .b32 %r<8>;
  .reg .b64 %b<8>;
  .reg .f64 %f<8>;
  ld.param.u64 %b0,[src];
  ld.param.u64 %b1,[dst];
  ld.param.u32 %r0,[n];
  mov.u32 %r1,%ctaid.x;
  mov.u32 %r2,%ntid.x;
  mov.u32 %r3,%tid.x;
  mad.lo.u32 %r4,%r1,%r2,%r3;
  setp.ge.u32 %p,%r4,%r0;
  @%p bra EXIT;
  mul.wide.u32 %b2,%r4,40;
  add.u64 %b3,%b0,%b2;
  ld.global.f64 %f0,[%b3];
  ld.global.f64 %f1,[%b3+8];
  ld.global.f64 %f2,[%b3+16];
  ld.global.f64 %f3,[%b3+24];
  ld.global.f64 %f5,[%b3+32];
  cvt.rzi.u32.f64 %r6,%f5;
  mul.rn.f64 %f3,%f3,0d3fd0000000000000;
  mov.u32 %r5,0;
LOOP:
  sub.rn.f64 %f4,%f0,%f2;
  mul.rn.f64 %f4,%f4,%f1;
  add.rn.f64 %f0,%f2,%f4;
  add.rn.f64 %f0,%f0,%f3;
  add.u32 %r5,%r5,1;
  setp.lt.u32 %p,%r5,%r6;
  @%p bra LOOP;
  mul.wide.u32 %b4,%r4,8;
  add.u64 %b5,%b1,%b4;
  st.global.f64 [%b5],%f0;
EXIT:
  ret;
}
"""
_CPU=None
_SWAP=None


def reading(value):
    try:
        number=float(value)
    except (TypeError,ValueError):
        return None
    return number if 0<=number<1e8 else None


def desktop_resources():
    global _CPU, _SWAP
    data={}
    try:
        values=list(map(int,Path('/proc/stat').read_text().splitlines()[0].split()[1:9]))
        idle=values[3]+values[4]
        total=sum(values)
        if _CPU and total>_CPU[0]:
            data['cpu_pct']=round(100*(1-(idle-_CPU[1])/(total-_CPU[0])),1)
        _CPU=(total,idle)
        mem={k.rstrip(':'):int(v) for line in Path('/proc/meminfo').read_text().splitlines()
             if (parts:=line.split()) and len(parts)>=2
             for k,v in [parts[:2]] if k in ('MemTotal:','MemAvailable:','SwapTotal:','SwapFree:')}
        data['ram_pct']=round(100*(1-mem['MemAvailable']/mem['MemTotal']),1)
        data['memory_available_mib']=mem['MemAvailable']//1024
        if 'SwapTotal' in mem and 'SwapFree' in mem:
            data['swap_used_mib']=(mem['SwapTotal']-mem['SwapFree'])//1024

    except (OSError,KeyError,ValueError,IndexError,ArithmeticError):
        pass
    try:
        with Path('/proc/pressure/memory').open() as source:
            for line in source:
                fields=line.split()
                if fields and fields[0]=='full':
                    data['memory_full_psi_pct']=float(dict(field.split('=',1) for field in fields[1:])['avg10'])
                    break
    except (OSError,KeyError,ValueError):
        pass
    try:
        with Path('/proc/pressure/cpu').open() as source:
            for line in source:
                fields=line.split()
                if fields and fields[0]=='some':
                    data['cpu_some_psi_pct']=float(dict(field.split('=',1) for field in fields[1:])['avg10'])
                    break
    except (OSError,KeyError,ValueError):
        pass
    try:
        pages={}
        with Path('/proc/vmstat').open() as source:
            for line in source:
                key,_,value=line.partition(' ')
                if key in ('pswpin','pswpout'):
                    pages[key]=int(value)
        if len(pages)==2:
            now=time.monotonic()
            count=sum(pages.values())
            if _SWAP is None or count<_SWAP[1]:
                _SWAP=(now,count,None)
            elif now-_SWAP[0]>=1:
                rate=(count-_SWAP[1])*os.sysconf('SC_PAGE_SIZE')/1048576/(now-_SWAP[0])
                _SWAP=(now,count,rate)
            if _SWAP[2] is not None:
                data['swap_io_mib_per_second']=round(_SWAP[2],3)
    except (OSError,KeyError,ValueError):
        pass
    return data


def query(*args):
    return subprocess.run(['nvidia-smi',*args,'--format=csv,noheader,nounits'],
                          timeout=3,check=True,text=True,capture_output=True).stdout


@lru_cache(maxsize=1)
def frameworks():
    from importlib.util import find_spec
    return {'driver_api':True,'nvcc_present':bool(shutil.which('nvcc')),
            **{name:find_spec(name) is not None for name in ('torch','cupy','numba','numpy','sklearn')}}


def snapshot():
    result=desktop_resources()
    try:
        text=query('--query-gpu='+','.join(FIELDS))
        for row in csv.reader(text.splitlines(),skipinitialspace=True):
            if len(row)!=len(FIELDS) or 'TITAN X' not in row[0].upper():
                continue
            gpu=dict(zip(NUMERIC,map(reading,row[5:])))
            gpu.update(model=row[0],bus=row[1],uuid=row[2],capability=row[3],driver=row[4],
                       architecture={'5.2':'Maxwell','6.1':'Pascal'}.get(row[3],'unknown'),
                       frameworks=frameworks())
            try:
                processes=list(csv.reader(query('--query-compute-apps=gpu_uuid,pid,process_name,used_gpu_memory')
                                          .splitlines(),skipinitialspace=True))
                if any(len(process)!=4 for process in processes):
                    raise ValueError('Detailed process telemetry unavailable')
                on_device=[process for process in processes if process[0].strip()==row[2]]
                gpu['other_compute']=any(process[1].strip()!=str(os.getpid()) for process in on_device)
                ollama=[reading(process[3]) for process in on_device if 'ollama' in process[2].lower()]
                names_known=all(process[2] and not process[2].startswith('[') for process in on_device)
                if names_known and all(value is not None for value in ollama):
                    gpu['ollama_mib']=sum(ollama)
            except (OSError,subprocess.SubprocessError):
                try:
                    processes=csv.reader(query('--query-compute-apps=gpu_uuid,pid').splitlines(),skipinitialspace=True)
                    gpu['other_compute']=any(len(p)==2 and p[0].strip()==row[2] and p[1].strip()!=str(os.getpid())
                                             for p in processes)
                except (OSError,subprocess.SubprocessError):
                    gpu['other_compute']=None
            except ValueError:
                # Some supported drivers return only the UUID and PID columns.
                gpu['other_compute']=any(len(p)>=2 and p[0].strip()==row[2] and p[1].strip()!=str(os.getpid())
                                         for p in processes)
            if all(gpu[k] is not None for k in ('used_mib','total_mib')):
                gpu['free_mib']=gpu['total_mib']-gpu['used_mib']
            try:
                optional=query('--id='+gpu['uuid'],
                               '--query-gpu=fan.speed,clocks.current.memory')
                fan,clock=next(csv.reader(optional.splitlines(),skipinitialspace=True))
                gpu.update(fan_pct=reading(fan),memory_clock_mhz=reading(clock))
            except (OSError,ValueError,StopIteration,subprocess.SubprocessError):
                pass
            result['gpu']=gpu
            break
    except (OSError,subprocess.SubprocessError):
        pass
    return result


class ResearchCooling:
    """Suspend at the configured limit and require cooling before resuming."""
    def __init__(self):
        self.cooling = False

    def blocked(self, snapshot, limit):
        temperature = (snapshot.get('gpu') or {}).get('temperature_c')
        if temperature is None:
            self.cooling = True
        elif temperature >= limit:
            self.cooling = True
        elif temperature <= limit - 4:
            self.cooling = False
        return self.cooling


class ResearchMemory:
    """Pause optional research under host memory pressure and recover with headroom."""
    def __init__(self):
        self.paused=False

    def reason(self, snapshot):
        available=snapshot.get('memory_available_mib')
        stall=snapshot.get('memory_full_psi_pct',0.)
        swap=snapshot.get('swap_io_mib_per_second',0.)
        if available is None:
            self.paused=True
            return 'Host memory telemetry unavailable'
        if available<1024 or stall>=2 or swap>=32:
            self.paused=True
        elif available>=1536 and stall<=.5 and swap<=8:
            self.paused=False
        return 'Yielding to host memory pressure' if self.paused else None


class ResearchCPU:
    """Give optional CPU experiments a separate scheduler-pressure backoff."""
    def __init__(self):
        self.paused=False

    def reason(self, snapshot):
        pressure=snapshot.get('cpu_some_psi_pct')
        if pressure is None:
            return 'Yielding to host CPU pressure' if self.paused else None
        if pressure>=20:
            self.paused=True
        elif pressure<=10:
            self.paused=False
        return 'Yielding to host CPU pressure' if self.paused else None


def particle_budget_mib(snapshot, configured, retained_bytes=0):
    """Budget current allocations with headroom for other desktop clients."""
    gpu = snapshot.get('gpu') or {}
    free, total = gpu.get('free_mib'), gpu.get('total_mib')
    if free is None or total is None:
        return 0
    reserve = max(1024, total * .15)
    return max(0, min(configured, int(free + retained_bytes / 1048576 - reserve)))


def admission(snapshot, settings, targets):
    gpu=snapshot.get('gpu')
    if not gpu or gpu['capability'] not in ('5.2','6.1'):
        return 'Compatible TITAN X telemetry unavailable'
    if gpu.get('temperature_c') is None or gpu['temperature_c']>=settings['limit_c']:
        return 'GPU thermal limit or unavailable temperature'
    if gpu.get('other_compute') is not False:
        return 'Yielding to inference or another compute client'
    if gpu.get('utilization_pct') is None or gpu['utilization_pct']>min(25,targets[1]):
        return 'Yielding to desktop or graphics load'
    if particle_budget_mib(snapshot,settings['vram_mb'])<16:
        return 'Reserving VRAM for the desktop'
    return power_reason(gpu, settings)


def power_reason(gpu, settings):
    present_power=gpu.get('power_w')
    operator_cap=settings.get('power_ceiling_w',0)
    if operator_cap and (present_power is None or present_power>=operator_cap):
        return 'Configured power admission ceiling or unavailable power reading'
    if present_power is not None and gpu.get('power_limit_w') and present_power>=.95*gpu['power_limit_w']:
        return 'GPU is near its current power limit'
    return None



def inflight_reason(snapshot, settings, cooling, memory):
    """Check safety without treating our own CUDA utilization as contention."""
    gpu = snapshot.get('gpu') or {}
    if cooling.blocked(snapshot, settings['limit_c']):
        return 'GPU cooling or thermal telemetry unavailable'
    if gpu.get('other_compute') is not False:
        return 'Yielding to inference or another compute client'
    return memory.reason(snapshot) or power_reason(gpu, settings)


INPUT_VALUES=98
OUTPUT_VALUES=48
ptr,u32,u64,size=c.c_void_p,c.c_uint32,c.c_uint64,c.c_size_t
BYTES_PER_PATH=(INPUT_VALUES+OUTPUT_VALUES)*c.sizeof(c.c_double)


class CUDAPaths:
    """One worker thread owns the context, kernel and reusable buffers."""

    ptx = PTX
    entry = b'paths'
    input_values = INPUT_VALUES
    output_values = OUTPUT_VALUES
    bytes_per_path = BYTES_PER_PATH

    def __init__(self):
        self.lib=None
        self.bus=None
        self.context=ptr()
        self.capacity=0
        self.x,self.y=u64(),u64()
        self.output=None

    def call(self,name,types,*args):
        function=getattr(self.lib,name)
        function.argtypes=types
        function.restype=c.c_int
        try:
            code=function(*args)
        except (TypeError,c.ArgumentError) as error:
            raise RuntimeError(f'{name} argument contract failed') from error
        if code:
            raise RuntimeError(f'{name} returned CUDA status {code}')

    def close(self):
        try:
            if self.context:
                self.call('cuCtxDestroy_v2',[ptr],self.context)
        finally:
            self.context=ptr()
            self.bus=None
            self.capacity=0
            self.x,self.y=u64(),u64()
            self.output=None

    def initialize(self,bus):
        if self.lib is None:
            self.lib=c.CDLL('libcuda.so.1')
        device=c.c_int()
        self.call('cuInit',[u32],0)
        self.call('cuDeviceGetByPCIBusId',[c.POINTER(c.c_int),c.c_char_p],c.byref(device),bus.encode())
        name=c.create_string_buffer(100)
        self.call('cuDeviceGetName',[ptr,c.c_int,c.c_int],name,100,device)
        self.name=name.value.decode()
        if 'TITAN X' not in self.name.upper():
            raise RuntimeError('CUDA device and admission inventory disagree')
        driver=c.c_int()
        self.call('cuDriverGetVersion',[c.POINTER(c.c_int)],c.byref(driver))
        self.driver_version=driver.value
        self.call('cuCtxCreate_v2',[c.POINTER(ptr),u32,c.c_int],c.byref(self.context),0,device)
        module,self.kernel=ptr(),ptr()
        self.call('cuModuleLoadData',[c.POINTER(ptr),ptr],c.byref(module),c.create_string_buffer(self.ptx.encode()))
        self.call('cuModuleGetFunction',[c.POINTER(ptr),ptr,c.c_char_p],c.byref(self.kernel),module,self.entry)
        self.kernel_start,self.kernel_end=ptr(),ptr()
        for event in (self.kernel_start,self.kernel_end):
            self.call('cuEventCreate',[c.POINTER(ptr),u32],c.byref(event),0)
        self.bus=bus

    def allocate(self,count):
        for buffer in (self.x,self.y):
            if buffer.value:
                self.call('cuMemFree_v2',[u64],buffer)
                buffer.value=0
        self.call('cuMemAlloc_v2',[c.POINTER(u64),size],c.byref(self.x),count*self.input_values*8)
        self.call('cuMemAlloc_v2',[c.POINTER(u64),size],c.byref(self.y),count*self.output_values*8)
        self.output=(c.c_double*(count*self.output_values))()
        self.capacity=count

    def paths(self,rows,gpu,budget_mib):
        started=time.perf_counter()
        count=len(rows)
        budget=budget_mib*1024*1024
        if not count or any(len(row)!=self.input_values for row in rows):
            raise ValueError('malformed CUDA batch')
        if count*self.bytes_per_path>budget:
            raise RuntimeError('CUDA batch exceeds allocated-buffer budget')
        bus=gpu['bus'][-12:]
        try:
            warm=self.bus==bus
            if not warm:
                self.close()
                self.initialize(bus)
            reused=self.capacity>=count and self.capacity*self.bytes_per_path<=budget
            if not reused:
                self.allocate(count)
            setup=time.perf_counter()-started

            values=array.array('d',chain.from_iterable(rows))
            source=(c.c_double*len(values)).from_buffer(values)
            copy_at=time.perf_counter()
            self.call('cuMemcpyHtoD_v2',[u64,ptr,size],self.x,source,c.sizeof(source))
            upload=time.perf_counter()-copy_at
            argc=u32(count)
            args=(ptr*3)(c.addressof(self.x),c.addressof(self.y),c.addressof(argc))
            launched=time.perf_counter()
            self.call('cuEventRecord',[ptr,ptr],self.kernel_start,None)
            self.call('cuLaunchKernel',[ptr,*([u32]*7),ptr,ptr,ptr],self.kernel,
                      (count+127)//128,1,1,128,1,1,0,None,args,None)
            self.call('cuEventRecord',[ptr,ptr],self.kernel_end,None)
            self.call('cuEventSynchronize',[ptr],self.kernel_end)
            dispatch=time.perf_counter()-launched
            kernel_ms=c.c_float()
            self.call('cuEventElapsedTime',[c.POINTER(c.c_float),ptr,ptr],
                      c.byref(kernel_ms),self.kernel_start,self.kernel_end)
            copy_at=time.perf_counter()
            self.call('cuMemcpyDtoH_v2',[ptr,u64,size],self.output,self.y,count*self.output_values*8)
            download=time.perf_counter()-copy_at
            result=[self.output[i:i+self.output_values] for i in range(0,count*self.output_values,self.output_values)]
        except Exception:
            self.close()
            raise
        return result,{'backend':'CUDA','device':self.name,'cuda_driver_api':self.driver_version,
                       'allocated_bytes':self.capacity*self.bytes_per_path,'context_reused':warm,
                       'buffers_reused':reused,'setup_seconds':setup,'kernel_seconds':kernel_ms.value/1000,
                       'dispatch_seconds':dispatch,
                       'upload_seconds':upload,'download_seconds':download,
                       'cuda_wall_seconds':time.perf_counter()-started}


class CUDAEndpoints(CUDAPaths):
    """Thermal grid trajectories with constant forcing and one requested endpoint."""
    ptx = ENDPOINT_PTX
    entry = b'endpoints'
    input_values = 5
    output_values = 1
    bytes_per_path = 48
