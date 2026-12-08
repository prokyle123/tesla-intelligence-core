"""Exact RC modal coefficients and bounded Maxwell trajectory dispatch."""
import ctypes as c
import math
import struct
import time

import numpy as np

from hardware import CUDAPaths, ptr, size, u32, u64

PROTOCOL = 'coupled-rc-v1'
BOUNDS = {
    # loss, heat gain, first latent capacity, first conductance, optional second node
    'rc2': ((.015,.30),(0.,1.5),(.35,1.8),(.10,1.2)),
    'rc3': ((.015,.30),(0.,1.5),(.35,1.8),(.10,1.2),(.35,1.8),(.10,1.2)),
}


def encode_modes(parameters, initial, family):
    """Transform positive-capacity networks into independent modes summed at the pack."""
    values = np.asarray(parameters, dtype=np.float64)
    low, high = np.asarray(BOUNDS[family]).T
    if (values.ndim != 2 or values.shape[1] != len(low) or not len(values)
            or not np.isfinite(values).all() or np.any(values<low) or np.any(values>high)
            or not math.isfinite(initial)):
        raise ValueError('Invalid coupled RC parameters')
    members = len(values)
    nodes = len(low)//2
    capacity = np.column_stack((np.ones(members),values[:,2::2]))
    conductance = values[:,3::2]
    laplacian = np.zeros((members,nodes,nodes))
    for index in range(nodes-1):
        laplacian[:,index:index+2,index:index+2] += conductance[:,index,None,None]*np.array([[1,-1],[-1,1]])
    laplacian[:,-1,-1] += values[:,0]
    scale = np.sqrt(capacity)
    eigenvalues, basis = np.linalg.eigh(laplacian/(scale[:,:,None]*scale[:,None,:]))
    pack = basis[:,0,:]
    ambient_projection = pack*np.einsum('mnj,mn->mj',basis,scale)
    equilibrium_heat = pack**2 * values[:,1,None]/eigenvalues
    modes = np.zeros((members,3,4))
    modes[:,:,0] = 1.
    modes[:,:nodes,:] = np.stack((eigenvalues,ambient_projection,equilibrium_heat,
                                  initial*ambient_projection),axis=-1)
    return modes


def cpu_paths(modes, forcing, guard=None):
    """Exact reference recurrence for irregular, piecewise-constant inputs."""
    rate, ambient_fraction, equilibrium_heat, state = np.moveaxis(modes,-1,0)
    state = state.copy()
    result = np.empty((len(modes),len(forcing)))
    for index,(dt,ambient,power) in enumerate(forcing):
        if guard and index%32==0:
            guard()
        response = -np.expm1(-rate*dt)
        state += response*(ambient_fraction*ambient + equilibrium_heat*power - state)
        result[:,index] = state.sum(axis=1)
    return result


def update_mode(offset):
    rate, ambient, heat, state = [f'%f{i}' for i in range(offset,offset+4)]
    # The worker validates rate * dt <= 1. The Taylor remainder is below 1/19!.
    coefficients = [(-1)**(i+1)/math.factorial(i) for i in range(1,19)]
    words = ['0d'+struct.pack('>d',value).hex() for value in coefficients]
    lines = [f'mul.f64 %f15, {rate}, %f12;', f'mov.f64 %f16, {words[-1]};']
    lines.extend(f'fma.rn.f64 %f16, %f16, %f15, {word};' for word in reversed(words[:-1]))
    lines.extend((f'mul.f64 %f16, %f16, %f15;',f'mul.f64 %f17, {ambient}, %f13;',
                  f'fma.rn.f64 %f17, {heat}, %f14, %f17;',f'sub.f64 %f17, %f17, {state};',
                  f'fma.rn.f64 {state}, %f16, %f17, {state};'))
    return '\n'.join(lines)


PTX = r"""
.version 6.0
.target sm_52
.address_size 64
.visible .entry coupled_path(
 .param .u64 modes, .param .u64 forcing, .param .u64 result,
 .param .u32 members, .param .u32 steps)
{
 .reg .pred %p<2>;
 .reg .b32 %r<8>;
 .reg .b64 %rd<7>;
 .reg .f64 %f<18>;
 mov.u32 %r0,%ctaid.x;
 mov.u32 %r1,%ntid.x;
 mov.u32 %r2,%tid.x;
 mad.lo.u32 %r3,%r0,%r1,%r2;
 ld.param.u32 %r4,[members];
 setp.ge.u32 %p0,%r3,%r4;
 @%p0 ret;
 ld.param.u32 %r5,[steps];
 ld.param.u64 %rd0,[modes];
 ld.param.u64 %rd1,[forcing];
 ld.param.u64 %rd2,[result];
 mul.wide.u32 %rd3,%r3,96;
 add.u64 %rd0,%rd0,%rd3;
 LOAD_MODES
 mul.wide.u32 %rd4,%r3,8;
 add.u64 %rd2,%rd2,%rd4;
 mul.wide.u32 %rd5,%r4,8;
 mov.u32 %r6,0;
 loop:
 ld.global.f64 %f12,[%rd1];
 ld.global.f64 %f13,[%rd1+8];
 ld.global.f64 %f14,[%rd1+16];
 UPDATE_MODES
 add.f64 %f17,%f3,%f7;
 add.f64 %f17,%f17,%f11;
 st.global.f64 [%rd2],%f17;
 add.u64 %rd1,%rd1,24;
 add.u64 %rd2,%rd2,%rd5;
 add.u32 %r6,%r6,1;
 setp.lt.u32 %p1,%r6,%r5;
 @%p1 bra loop;
 ret;
}
""".replace('LOAD_MODES','\n'.join(f'ld.global.f64 %f{i},[%rd0+{8*i}];' for i in range(12))
            ).replace('UPDATE_MODES','\n'.join(update_mode(offset) for offset in (0,4,8)))


class CUDACoupled(CUDAPaths):
    ptx = PTX
    entry = b'coupled_path'

    def paths(self, modes, forcing, *, gpu, budget_mib):
        modes=np.ascontiguousarray(modes,dtype=np.float64)
        forcing=np.ascontiguousarray(forcing,dtype=np.float64)
        members,steps=len(modes),len(forcing)
        if (modes.shape!=(members,3,4) or forcing.shape!=(steps,3) or not 1<=members<=8192
                or not 1<=steps<=449 or not np.isfinite(modes).all() or not np.isfinite(forcing).all()
                or np.any(modes[:,:,0]<=0) or np.any(forcing[:,0]<=0)
                or modes[:,:,0].max()*forcing[:,0].max()>1):
            raise ValueError('Invalid coupled RC dispatch shape or timestep')
        output=np.empty((steps,members))
        needed=modes.nbytes+forcing.nbytes+output.nbytes
        budget=budget_mib*1048576
        if needed>budget:
            raise ValueError('Coupled RC dispatch exceeds the CUDA memory budget')
        started=time.perf_counter()
        try:
            bus=gpu['bus'][-12:]
            if self.bus!=bus:
                self.close()
                self.initialize(bus)
            self.call('cuCtxSetCurrent',[ptr],self.context)
            if not needed<=self.capacity<=budget:
                if self.x.value:
                    self.call('cuMemFree_v2',[u64],self.x)
                    self.x=u64()
                self.call('cuMemAlloc_v2',[c.POINTER(u64),size],c.byref(self.x),needed)
                self.capacity=needed
            setup=time.perf_counter()-started
            forcing_address=u64(self.x.value+modes.nbytes)
            output_address=u64(forcing_address.value+forcing.nbytes)
            upload_at=time.perf_counter()
            self.call('cuMemcpyHtoD_v2',[u64,ptr,size],self.x,modes.ctypes.data,modes.nbytes)
            self.call('cuMemcpyHtoD_v2',[u64,ptr,size],forcing_address,forcing.ctypes.data,forcing.nbytes)
            upload=time.perf_counter()-upload_at
            args=(self.x,forcing_address,output_address,u32(members),u32(steps))
            values=(ptr*len(args))(*(c.addressof(arg) for arg in args))
            self.call('cuEventRecord',[ptr,ptr],self.kernel_start,None)
            self.call('cuLaunchKernel',[ptr,*([u32]*7),ptr,ptr,ptr],self.kernel,
                      (members+63)//64,1,1,64,1,1,0,None,values,None)
            self.call('cuEventRecord',[ptr,ptr],self.kernel_end,None)
            self.call('cuEventSynchronize',[ptr],self.kernel_end)
            download_at=time.perf_counter()
            self.call('cuMemcpyDtoH_v2',[ptr,u64,size],output.ctypes.data,output_address,output.nbytes)
            download=time.perf_counter()-download_at
            elapsed=c.c_float()
            self.call('cuEventElapsedTime',[c.POINTER(c.c_float),ptr,ptr],c.byref(elapsed),
                      self.kernel_start,self.kernel_end)
            return output.T, {'setup_seconds':setup,'upload_seconds':upload,
                              'download_seconds':download,'kernel_seconds':elapsed.value/1000,
                              'allocated_bytes':self.capacity}
        except Exception:
            self.close()
            raise
