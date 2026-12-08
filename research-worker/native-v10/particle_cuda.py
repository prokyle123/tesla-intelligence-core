"""Native Maxwell CUDA propagation and Gaussian log likelihood via the driver API."""
import ctypes as c
import time

from hardware import CUDAPaths, ptr, size, u32, u64

# Inline Horner form of 1-exp(-x) for 0 < x <= .075 (remainder < 3e-16).
PTX = r"""
.version 6.0
.target sm_52
.address_size 64

.visible .entry particle_step(
    .param .u64 input, .param .u64 noise, .param .u64 output, .param .u32 count,
    .param .f64 dt, .param .f64 ambient, .param .f64 power,
    .param .f64 measured, .param .f64 inv_var)
{
    .reg .pred %p;
    .reg .b32 %r<6>;
    .reg .b64 %rd<9>;
    .reg .f64 %f<14>;
    mov.u32 %r1, %ctaid.x;
    mov.u32 %r2, %ntid.x;
    mov.u32 %r3, %tid.x;
    mad.lo.u32 %r4, %r1, %r2, %r3;
    ld.param.u32 %r5, [count];
    setp.ge.u32 %p, %r4, %r5;
    @%p ret;
    ld.param.u64 %rd1, [input];
    ld.param.u64 %rd2, [output];
    mul.wide.u32 %rd3, %r4, 24;
    mul.wide.u32 %rd4, %r4, 16;
    add.u64 %rd5, %rd1, %rd3;
    add.u64 %rd6, %rd2, %rd4;
    ld.global.f64 %f1, [%rd5];
    ld.global.f64 %f2, [%rd5+8];
    ld.global.f64 %f3, [%rd5+16];
    ld.param.u64 %rd7, [noise];
    mul.wide.u32 %rd8, %r4, 8;
    add.u64 %rd7, %rd7, %rd8;
    ld.global.f64 %f4, [%rd7];
    ld.param.f64 %f5, [dt];
    ld.param.f64 %f6, [ambient];
    ld.param.f64 %f7, [power];
    ld.param.f64 %f8, [measured];
    ld.param.f64 %f9, [inv_var];
    mul.f64 %f10, %f2, %f5;
    mov.f64 %f11, C8;
    fma.rn.f64 %f11, %f11, %f10, C7;
    fma.rn.f64 %f11, %f11, %f10, C6;
    fma.rn.f64 %f11, %f11, %f10, C5;
    fma.rn.f64 %f11, %f11, %f10, C4;
    fma.rn.f64 %f11, %f11, %f10, C3;
    fma.rn.f64 %f11, %f11, %f10, C2;
    fma.rn.f64 %f11, %f11, %f10, C1;
    mul.f64 %f11, %f11, %f10;
    mul.f64 %f12, %f3, %f7;
    div.rn.f64 %f12, %f12, %f2;
    sub.f64 %f13, %f6, %f1;
    add.f64 %f13, %f13, %f12;
    fma.rn.f64 %f1, %f13, %f11, %f1;
    add.f64 %f1, %f1, %f4;
    sub.f64 %f8, %f1, %f8;
    mul.f64 %f8, %f8, %f8;
    mul.f64 %f9, %f9, C2;
    mul.f64 %f8, %f8, %f9;
    st.global.f64 [%rd6], %f1;
    st.global.f64 [%rd6+8], %f8;
    ret;
}
"""
for degree, coefficient in enumerate((1.,-.5,1/6,-1/24,1/120,-1/720,1/5040,-1/40320),1):
    import struct
    PTX = PTX.replace(f'C{degree}', '0d'+struct.pack('>d',coefficient).hex())


class CUDAParticles(CUDAPaths):
    ptx = PTX
    entry = b'particle_step'
    bytes_per_particle = 48

    def allocate(self, count):
        import numpy as np

        for buffer in (self.x,self.y):
            if buffer.value:
                self.call('cuMemFree_v2',[u64],buffer)
                buffer.value=0
        self.call('cuMemAlloc_v2',[c.POINTER(u64),size],c.byref(self.x),count*32)
        self.call('cuMemAlloc_v2',[c.POINTER(u64),size],c.byref(self.y),count*16)
        self.output=np.empty((count,2))
        self.capacity=count

    def step(self, states, innovation, dt, ambient, power, measured, inverse, *, gpu, budget_mib):
        count=len(states)
        if states.shape!=(count,3) or innovation.shape!=(count,):
            raise ValueError('Invalid CUDA particle input shapes')
        bus=gpu['bus'][-12:]
        ceiling=budget_mib*1024*1024
        if count*self.bytes_per_particle>ceiling:
            self.close()
            raise RuntimeError('Particle batch exceeds CUDA memory budget')
        warm=self.bus==bus
        buffers_reused=warm and count<=self.capacity and self.capacity*self.bytes_per_particle<=ceiling
        try:
            setup_at=time.perf_counter()
            if not warm:
                self.close()
                self.initialize(bus)
            if not buffers_reused:
                self.allocate(count)
            setup_seconds=time.perf_counter()-setup_at
            host_at=time.perf_counter()
            import numpy as np
            incoming=np.ascontiguousarray(states,dtype=np.float64)
            noise=np.ascontiguousarray(innovation,dtype=np.float64)
            outgoing=self.output[:count]
            noise_address=u64(self.x.value+incoming.nbytes)
            host_seconds=time.perf_counter()-host_at
            upload_at=time.perf_counter()
            self.call('cuMemcpyHtoD_v2',[u64,ptr,size],self.x,incoming.ctypes.data,incoming.nbytes)
            self.call('cuMemcpyHtoD_v2',[u64,ptr,size],noise_address,noise.ctypes.data,noise.nbytes)
            upload_seconds=time.perf_counter()-upload_at
            values=(self.x,noise_address,self.y,u32(count),*(c.c_double(value) for value in
                                               (dt,ambient,power,measured,inverse)))
            args=(ptr*len(values))(*(c.addressof(value) for value in values))
            self.call('cuEventRecord',[ptr,ptr],self.kernel_start,None)
            self.call('cuLaunchKernel',[ptr,*([u32]*7),ptr,ptr,ptr],self.kernel,
                      (count+127)//128,1,1,128,1,1,0,None,args,None)
            self.call('cuEventRecord',[ptr,ptr],self.kernel_end,None)
            # Blocking device-to-host copy on the same stream waits for the
            # recorded kernel event. No additional host-side event wait is needed.
            download_at=time.perf_counter()
            self.call('cuMemcpyDtoH_v2',[ptr,u64,size],outgoing.ctypes.data,self.y,outgoing.nbytes)
            download_seconds=time.perf_counter()-download_at
            event_ms=c.c_float()
            self.call('cuEventElapsedTime',[c.POINTER(c.c_float),ptr,ptr],
                      c.byref(event_ms),self.kernel_start,self.kernel_end)
        except Exception:
            self.close()
            raise
        return outgoing[:,0],outgoing[:,1],{
            'kernel_seconds':event_ms.value/1000,'allocated_bytes':self.capacity*self.bytes_per_particle,
            'context_reused':warm,'buffers_reused':buffers_reused,'device':self.name,
            'setup_seconds':setup_seconds,'host_pack_seconds':host_seconds,
            'upload_seconds':upload_seconds,'download_seconds':download_seconds}


def smoke(gpu):
    import numpy as np
    from particle import cpu_step, CUDA_TOLERANCE

    states=np.array([[45.,.015,0.],[55.,.30,5.],[42.,.1,2.]])
    noise=np.array([-.5,0.,.75])
    inputs=(states,noise,.25,35.,1.25,50.,.64)
    start=time.perf_counter()
    cuda=CUDAParticles()
    try:
        temp,like,metrics=cuda.step(*inputs,gpu=gpu,budget_mib=16)
        expected=cpu_step(*inputs)
        error=max(float(np.max(np.abs(temp-expected[0]))),float(np.max(np.abs(like-expected[1]))))
        if error>CUDA_TOLERANCE or not metrics['kernel_seconds']>0:
            raise RuntimeError('Particle CUDA smoke failed')
        return {**metrics,'max_disagreement':error,'wall_seconds':time.perf_counter()-start}
    finally:
        cuda.close()


def benchmark_populations(gpu,budget_mib,lease_pending):
    """One bounded numerical fixture per population; convergence uses measured visits in the queue."""
    from contextlib import closing
    import numpy as np
    from particle import CUDA_TOLERANCE, GPU_POPULATIONS, cpu_step

    results=[]
    with closing(CUDAParticles()) as cuda:
        for count in (*GPU_POPULATIONS, 2097152, 4194304, 8388608):
            if count<16384:
                continue
            if lease_pending():
                break
            if count*cuda.bytes_per_particle>budget_mib*1048576:
                results.append({'population':count,'status':'MEMORY_BUDGET'})
                continue
            # The fixture retains roughly 128 bytes per particle across
            # input staging, device buffers and warm host buffers.
            import hardware
            resources=hardware.snapshot()
            available=resources.get('memory_available_mib')
            if available is None or count*128>available*1048576/4:
                results.append({'population':count,'status':'HOST_MEMORY_BUDGET'})
                continue
            points=np.linspace(0.,1.,count)
            states=np.column_stack((47.+12*points,.015+.285*points,5*points))
            innovation=points-.5
            inputs=(states,innovation,.25,35.,1.25,50.,.64)
            cuda.step(*inputs,gpu=gpu,budget_mib=budget_mib)
            if lease_pending():
                break
            started=time.perf_counter()
            temp,like,evidence=cuda.step(*inputs,gpu=gpu,budget_mib=budget_mib)
            seconds=time.perf_counter()-started
            indices=np.linspace(0,count-1,48,dtype=int)
            exp,likelihood=cpu_step(states[indices],innovation[indices],*inputs[2:])
            error=max(float(np.max(np.abs(temp[indices]-exp))),float(np.max(np.abs(like[indices]-likelihood))))
            if error>CUDA_TOLERANCE:
                raise RuntimeError('Population benchmark CPU/CUDA mismatch')
            results.append({'population':count,'status':'VERIFIED_SYNTHETIC_KERNEL_FIXTURE',
                            'wall_seconds':seconds,'updates_per_second':count/seconds,
                            'max_disagreement':error,**evidence})
    return results


def installation_check():
    from contextlib import closing
    from pathlib import Path
    import json
    import engine
    import gpu_lease
    import hardware

    path=Path('/var/lib/ghost-research-lab/lab.sqlite3')
    with closing(engine.connect(path)) as db:
        try:
            with gpu_lease.slot(path):
                gpu=hardware.snapshot()
                settings=engine.config(db)
                reason=hardware.admission(gpu,settings,engine.MODES[settings['mode']])
                if gpu_lease.active(db,time.time()):
                    reason='Enrolled inference lease'
                evidence=({'status':'DEFERRED','reason':reason} if reason else
                          {'status':'VERIFIED_CUDA',**smoke(gpu['gpu'])})
                if not reason:
                    def should_yield():
                        if gpu_lease.active(db,time.time()):
                            return True
                        current=hardware.snapshot().get('gpu') or {}
                        temperature=current.get('temperature_c')
                        return (current.get('other_compute') is not False or temperature is None
                                or temperature>=settings['limit_c'])

                    evidence['population_benchmarks']=benchmark_populations(
                        gpu['gpu'],settings['vram_mb'],should_yield)
        except BlockingIOError:
            evidence={'status':'DEFERRED','reason':'Research GPU slot is in use'}
    print(json.dumps(evidence))


if __name__=='__main__':
    installation_check()
