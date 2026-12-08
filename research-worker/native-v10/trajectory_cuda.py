"""Fuse each fixed-coefficient thermal trajectory into one Maxwell dispatch."""
import ctypes as c
import math
import struct
import time

from hardware import CUDAPaths, ptr, size, u32, u64

# Retained telemetry steps are at most 300 seconds and fast rates at most
# 1.5/hour. The Taylor remainder at their product (0.125) is below 1e-20.
def update(state, rate):
    lines = [f'mul.f64 %f12, {rate}, %f9;']
    coefficients = [(-1)**(n+1)/math.factorial(n) for n in range(1, 13)]
    words = ['0d'+struct.pack('>d', value).hex() for value in coefficients]
    lines.append(f'mov.f64 %f13, {words[-1]};')
    lines.extend(f'fma.rn.f64 %f13, %f13, %f12, {word};' for word in reversed(words[:-1]))
    lines.extend(('mul.f64 %f13, %f13, %f12;',
                  'mul.f64 %f14, %f10, %f2;',
                  f'div.rn.f64 %f14, %f14, {rate};',
                  f'sub.f64 %f15, %f11, {state};',
                  'add.f64 %f15, %f15, %f14;',
                  f'fma.rn.f64 {state}, %f13, %f15, {state};'))
    return '\n'.join(lines)


PTX = r"""
.version 6.0
.target sm_52
.address_size 64
.visible .entry thermal_path(
    .param .u64 parameters, .param .u64 forcing, .param .u64 result,
    .param .u32 members, .param .u32 steps, .param .f64 initial)
{
    .reg .pred %p<3>;
    .reg .b32 %r<8>;
    .reg .b64 %rd<9>;
    .reg .f64 %f<18>;
    mov.u32 %r1,%ctaid.x;
    mov.u32 %r2,%ntid.x;
    mov.u32 %r3,%tid.x;
    mad.lo.u32 %r4,%r1,%r2,%r3;
    ld.param.u32 %r5,[members];
    setp.ge.u32 %p0,%r4,%r5;
    @%p0 ret;
    ld.param.u32 %r6,[steps];
    ld.param.u64 %rd0,[parameters];
    ld.param.u64 %rd1,[forcing];
    ld.param.u64 %rd2,[result];
    mul.wide.u32 %rd3,%r4,32;
    add.u64 %rd0,%rd0,%rd3;
    ld.global.f64 %f1,[%rd0];
    ld.global.f64 %f2,[%rd0+8];
    ld.global.f64 %f3,[%rd0+16];
    ld.global.f64 %f4,[%rd0+24];
    ld.param.f64 %f5,[initial];
    mov.f64 %f6,%f5;
    mul.wide.u32 %rd4,%r4,8;
    add.u64 %rd2,%rd2,%rd4;
    mul.wide.u32 %rd5,%r5,8;
    mov.u32 %r7,0;
    setp.eq.f64 %p1,%f4,0d0000000000000000;
loop:
    ld.global.f64 %f9,[%rd1];
    ld.global.f64 %f11,[%rd1+8];
    ld.global.f64 %f10,[%rd1+16];
    PACK_UPDATE
    @%p1 bra single;
    FAST_UPDATE
    sub.f64 %f16,%f6,%f5;
    fma.rn.f64 %f17,%f16,%f4,%f5;
    bra save;
single:
    mov.f64 %f17,%f5;
save:
    st.global.f64 [%rd2],%f17;
    add.u64 %rd1,%rd1,24;
    add.u64 %rd2,%rd2,%rd5;
    add.u32 %r7,%r7,1;
    setp.lt.u32 %p2,%r7,%r6;
    @%p2 bra loop;
    ret;
}
""".replace('PACK_UPDATE', update('%f5', '%f1')).replace('FAST_UPDATE', update('%f6', '%f3'))


class CUDATrajectories(CUDAPaths):
    ptx = PTX
    entry = b'thermal_path'

    def paths(self, parameters, forcing, initial, *, gpu, budget_mib):
        import numpy as np
        parameters=np.ascontiguousarray(parameters,dtype=np.float64)
        forcing=np.ascontiguousarray(forcing,dtype=np.float64)
        members, steps = len(parameters), len(forcing)
        if parameters.shape!=(members,4) or forcing.shape!=(steps,3):
            raise ValueError('Invalid fused trajectory input shape')
        needed = parameters.nbytes + forcing.nbytes + members*steps*8
        if (not 1 <= members <= 1024 or not 1 <= steps <= 449
                or needed > budget_mib*1048576):
            raise ValueError('Trajectory batch exceeds bounded CUDA capacity')
        start = time.perf_counter()
        bus = gpu['bus'][-12:]
        if self.bus != bus:
            self.close()
            self.initialize(bus)
        self.call('cuCtxSetCurrent',[ptr],self.context)
        if not needed <= self.capacity <= budget_mib*1048576:
            if self.x.value:
                self.call('cuMemFree_v2',[u64],self.x)
            self.x=u64()
            self.call('cuMemAlloc_v2',[c.POINTER(u64),size],c.byref(self.x),needed)
            self.capacity = needed
        setup = time.perf_counter() - start
        forcing_device = u64(self.x.value + parameters.nbytes)
        result_device = u64(forcing_device.value + forcing.nbytes)
        output = np.empty((steps,members))
        upload = time.perf_counter()
        self.call('cuMemcpyHtoD_v2',[u64,ptr,size],self.x,parameters.ctypes.data,parameters.nbytes)
        self.call('cuMemcpyHtoD_v2',[u64,ptr,size],forcing_device,forcing.ctypes.data,forcing.nbytes)
        upload = time.perf_counter() - upload
        args=(self.x,forcing_device,result_device,u32(members),u32(steps),c.c_double(initial))
        values=(ptr*len(args))(*(c.addressof(arg) for arg in args))
        self.call('cuEventRecord',[ptr,ptr],self.kernel_start,None)
        self.call('cuLaunchKernel',[ptr,*([u32]*7),ptr,ptr,ptr],self.kernel,
                  (members+31)//32,1,1,32,1,1,0,None,values,None)
        self.call('cuEventRecord',[ptr,ptr],self.kernel_end,None)
        download = time.perf_counter()
        self.call('cuMemcpyDtoH_v2',[ptr,u64,size],output.ctypes.data,result_device,output.nbytes)
        download = time.perf_counter() - download
        elapsed=c.c_float()
        self.call('cuEventElapsedTime',[c.POINTER(c.c_float),ptr,ptr],
                  c.byref(elapsed),self.kernel_start,self.kernel_end)
        return output.T, {'allocated_bytes':self.capacity,'setup_seconds':setup,
                          'upload_seconds':upload,'download_seconds':download,
                          'kernel_seconds':elapsed.value/1000}
