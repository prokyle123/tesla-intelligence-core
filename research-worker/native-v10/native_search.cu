// Maxwell-compatible FP64 trajectory objective. Each GPU thread evaluates one candidate.
extern "C" __device__ __forceinline__ double retained_fraction(double x) {
    // x = rate * dt, bounded by 1.5/h * 300 s = 0.125.
    // Evaluate (1 - exp(-x))/x as a degree-nine Taylor polynomial.
    double c = -1.0 / 3628800.0;
    c = fma(c, x,  1.0 / 362880.0);
    c = fma(c, x, -1.0 / 40320.0);
    c = fma(c, x,  1.0 / 5040.0);
    c = fma(c, x, -1.0 / 720.0);
    c = fma(c, x,  1.0 / 120.0);
    c = fma(c, x, -1.0 / 24.0);
    c = fma(c, x,  1.0 / 6.0);
    c = fma(c, x, -0.5);
    return x * fma(c, x, 1.0);
}

extern "C" __global__ void trajectory_objective(
    const double *pack, const double *parameters, double *result,
    unsigned int steps, unsigned int candidates, unsigned int dual
) {
    const unsigned int i = blockIdx.x * blockDim.x + threadIdx.x;
    if (i >= candidates) return;
    const double rate = parameters[4*i];
    const double heat = parameters[4*i+1];
    const double fast = parameters[4*i+2];
    const double mix = parameters[4*i+3];
    const double gain_slow = heat / rate;
    const double gain_fast = dual ? heat / fast : 0.0;
    double slow = 0.0, quick = 0.0, mae = 0.0, robust = 0.0;
    for (unsigned int j = 0; j < steps; ++j) {
        const double *row = pack + 7*j;
        if (row[6] != 0.0) slow = quick = row[5];
        slow = fma(retained_fraction(rate * row[0]), fma(gain_slow, row[2], row[1]) - slow, slow);
        double prediction = slow;
        if (dual) {
            quick = fma(retained_fraction(fast * row[0]), fma(gain_fast, row[2], row[1]) - quick, quick);
            prediction = fma(mix, quick-slow, slow);
        }
        const double error = fabs(row[3] - prediction);
        const double loss = error <= 2.0 ? 0.25*error*error : error-1.0;
        mae = fma(row[4], error, mae);
        robust = fma(row[4], loss, robust);
    }
    result[2*i] = mae;
    result[2*i+1] = robust;
}
