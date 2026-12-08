package com.ghost.winter.phone;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.ContextWrapper;
import android.content.SharedPreferences;
import android.os.Bundle;
import android.os.SystemClock;
import com.qualcomm.qti.QnnDelegate;
import org.json.JSONArray;
import org.json.JSONObject;
import org.tensorflow.lite.Interpreter;
import java.io.File;
import java.io.InputStream;
import java.lang.reflect.Method;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.Map;

public final class EdgeQnnProbe extends Instrumentation {
    private static final int ROWS = 1024;
    private String checkpointStage;
    private boolean residualOnly;
    private boolean gpuBenchmark;
    private String v9;

    @Override public void onCreate(Bundle args) {
        super.onCreate(args);
        checkpointStage = args.getString("checkpoint");
        residualOnly = "true".equals(args.getString("residual"));
        gpuBenchmark = "true".equals(args.getString("gpu_benchmark"));
        v9 = args.getString("v9");
        start();
    }

    @Override public void onStart() {
        Bundle report = new Bundle();
        if (v9 != null) {
            long genesisDiagnosticStart = SystemClock.elapsedRealtimeNanos();
            try {
                requireComputeAllowed();
                JSONObject inputs = new JSONObject(new String(java.nio.file.Files.readAllBytes(
                    new File(getTargetContext().getFilesDir(),"edge-v9-input.json").toPath()),
                    java.nio.charset.StandardCharsets.UTF_8));
                JSONObject model = inputs.getJSONArray("cases").getJSONObject(0);
                double[][] rows = EdgeAcceleratorBenchmark.INSTANCE.parseRows(model.getJSONArray("rows"));
                double[] weights = EdgeAcceleratorBenchmark.INSTANCE.parseWeights(model.getJSONArray("weights"));
                kotlin.jvm.functions.Function0<kotlin.Unit> guard = () -> {
                    requireComputeAllowed();
                    return kotlin.Unit.INSTANCE;
                };
                JSONArray results;
                if (v9.equals("diagnostic")) {
    results = new JSONArray();

    double[] reference =
        EdgeAcceleratorBenchmark.INSTANCE.cpu(rows, weights);

    for (int shape : new int[]{256,1024,4096,16384}) {
        guard.invoke();

        if (rows.length > shape) continue;

        JSONObject diagnostic = new JSONObject()
            .put("shape", shape)
            .put("rows", rows.length)
            .put("source", model.getString("source"))
            .put("horizon", model.getString("horizon"));

        JSONArray cpuValues = new JSONArray();
        for (double value : reference) {
            cpuValues.put(value);
        }
        diagnostic.put("cpu_reference", cpuValues);

        try (EdgeHtpSession session =
                new EdgeHtpSession(getTargetContext())) {

            HtpSessionResult execution =
                session.execute(rows, weights, shape, guard);

            double[] predicted =
                execution.getBatch().getPredicted();

            double gap =
                EdgeAcceleratorBenchmark.INSTANCE.gap(
                    reference, predicted);

            JSONArray outputs = new JSONArray();

            for (double value : predicted) {
                outputs.put(Double.isFinite(value)
                    ? (Object) value : JSONObject.NULL);
            }

            diagnostic
                .put("htp_predictions", outputs)
                .put("maximum_gap_f",
                    Double.isFinite(gap)
                        ? (Object) gap : JSONObject.NULL)
                .put("tolerance_f", 0.0005)
                .put("numerical_pass",
                    Double.isFinite(gap) && gap <= 0.0005);

        } catch (Exception failure) {
            diagnostic.put("error", failure.toString());
            diagnostic.put("stack",
                android.util.Log.getStackTraceString(failure));
        }

        android.util.Log.i(
            "GhostGenesisPrecision",
            diagnostic.toString());

        results.put(diagnostic);
    }

    report.putString("stream", results.toString() + "\n");

} else if (v9.equals("research")) {
                    results=EdgeAcceleratorBenchmark.INSTANCE.research(getTargetContext(),inputs.getJSONArray("cases"),guard);
                    java.nio.file.Files.write(new File(getTargetContext().getFilesDir(),"edge-v9-receipt.json").toPath(),
                        results.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    report.putInt("measured_cases",results.length());
                } else if (v9.equals("routing")) {
                    results = genesisRouting(
                        inputs.getJSONArray("cases"), guard);
                    report.putString("stream",
                        results.toString() + "\n");
                } else if (v9.equals("session")) {
                    results = EdgeHtpSessionProbe.INSTANCE.run(
                        getTargetContext(), rows, weights, guard);
                    report.putString("stream",
                        results.toString() + "\n");
                } else if (v9.equals("cache")) {
                    results=EdgeAcceleratorBenchmark.INSTANCE.cacheProbe(getTargetContext(),rows,weights,guard);
                    report.putString("stream",results.toString()+"\n");
                } else {
                    results=EdgeAcceleratorBenchmark.INSTANCE.run(getTargetContext(),rows,weights,guard);
                    ComputeTelemetry.Companion.get(getTargetContext()).putRecord("edge-v9-calibration",
                        new JSONObject().put("batches",results).put("at",System.currentTimeMillis()));
                    report.putString("stream",results.toString()+"\n");
                }
                try {
                    ComputeTelemetry.Companion.get(getTargetContext()).checkpoint(
                        "diagnostic:"+java.util.UUID.randomUUID(),System.currentTimeMillis(),
                        SystemClock.elapsedRealtimeNanos()-genesisDiagnosticStart);
                } catch (Exception ignored) { }
                finish(Activity.RESULT_OK,report);
            } catch (Throwable failure) {
                report.putString("stream",failure.toString()+"\n");
                finish(Activity.RESULT_CANCELED,report);
            }
            return;
        }
        if (gpuBenchmark) {
            try {
                requireComputeAllowed();
                JSONObject study = ComputeTelemetry.Companion.get(getTargetContext()).getRecord("benchmark-spec");
                if (study == null) throw new IllegalStateException("No retained verified replay");
                JSONArray data = study.getJSONArray("rows");
                double[][] rows = new double[data.length()][4];
                for (int i = 0; i < rows.length; i++) {
                    for (int j = 0; j < 4; j++) rows[i][j] = data.getJSONArray(i).getDouble(j);
                }
                JSONArray savedWeights = study.getJSONObject("model").getJSONArray("weights");
                double[] weights = new double[savedWeights.length()];
                for (int i = 0; i < weights.length; i++) weights[i] = savedWeights.getDouble(i);
                JSONArray results = new JSONArray();
                for (int size : new int[]{256, 1024, 8192}) {
                    requireComputeAllowed();
                    EdgeEvaluation measured = EdgeInference.INSTANCE.evaluate(rows, weights, true, size);
                    results.put(measured.getBenchmark().put("render_backend", measured.getBackend()));
                }
                report.putString("stream", results.toString() + "\n");
                finish(Activity.RESULT_OK, report);
            } catch (Throwable failure) {
                report.putString("stream", failure.getClass().getSimpleName() + ": " + failure.getMessage() + "\n");
                finish(Activity.RESULT_CANCELED, report);
            }
            return;
        }
        if (checkpointStage != null) {
            try {
                verifyCheckpoint(checkpointStage);
                report.putString("stream", "Isolated device checkpoint " + checkpointStage + " verified.\n");
                finish(Activity.RESULT_OK, report);
            } catch (Throwable failure) {
                Throwable cause = failure.getCause() != null ? failure.getCause() : failure;
                report.putString("stream", cause.toString() + "\n");
                finish(Activity.RESULT_CANCELED, report);
            }
            return;
        }
        try (InputStream source = getContext().getAssets().open("edge-probe.tflite")) {
            requireComputeAllowed();
            byte[] model = source.readAllBytes();
            ByteBuffer buffer = ByteBuffer.allocateDirect(model.length).order(ByteOrder.nativeOrder());
            buffer.put(model).rewind();
            float[][] features = new float[ROWS][3];
            float[][] baseline = new float[ROWS][1];
            for (int i = 0; i < ROWS; i++) {
                features[i][0] = (i % 17 - 8) * .1f;
                features[i][1] = i % 3 * .25f;
                features[i][2] = (i % 29 - 14) * .03f;
                baseline[i][0] = 30 + i % 25;
            }
            Object[] inputs = {features, baseline};
            float[][] reference = new float[ROWS][1];
            try (Interpreter cpu = new Interpreter(buffer, new Interpreter.Options().setNumThreads(1))) {
                report.putLong("cpu_ns_per_batch", measure(cpu, inputs, reference, null));
            }
            requireComputeAllowed();
            QnnDelegate.Options options = new QnnDelegate.Options();
            options.setBackendType(QnnDelegate.Options.BackendType.HTP_BACKEND);
            options.setHtpPrecision(QnnDelegate.Options.HtpPrecision.HTP_PRECISION_FP16);
            options.setLogLevel(QnnDelegate.Options.LogLevel.LOG_LEVEL_INFO);
            options.setProfiling(QnnDelegate.Options.ProfilingOptions.BASIC_PROFILING);
            options.setSkelLibraryDir(getContext().getApplicationInfo().nativeLibraryDir);
            float[][] predicted = new float[ROWS][1];
            buffer.rewind();
            try (QnnDelegate htp = new QnnDelegate(options);
                 Interpreter engine = new Interpreter(buffer, new Interpreter.Options().setUseXNNPACK(false).addDelegate(htp))) {
                Object[] acceleratorInputs = residualOnly ? new Object[]{features, new float[ROWS][1]} : inputs;
                report.putLong("htp_delegate_requested_ns_per_batch",
                    measure(engine, acceleratorInputs, predicted, residualOnly ? baseline : null));
            }
            float disagreement = 0;
            for (int i = 0; i < ROWS; i++) disagreement = Math.max(disagreement, Math.abs(reference[i][0] - predicted[i][0]));
            report.putFloat("max_disagreement_f", disagreement);
            report.putBoolean("baseline_added_on_cpu", residualOnly);
            report.putBoolean("within_pi_replay_tolerance", Float.isFinite(disagreement) && disagreement <= .005f);
            report.putString("stream", "Runtime partition messages required to verify HTP delegation.\n");
            finish(Activity.RESULT_OK, report);
        } catch (Throwable failure) {
            report.putString("stream", failure.getClass().getSimpleName() + ": " + failure.getMessage() + "\n");
            finish(Activity.RESULT_CANCELED, report);
        }
    }

    private void requireComputeAllowed() {
        SharedPreferences prefs = EdgePreferences.INSTANCE.get(getTargetContext());
        String mode = prefs.getBoolean("computeChargingOnly", false)
            ? "Charging research" : prefs.getString("mode", "Automatic");
        EdgeDecision decision = new EdgePolicy(prefs.getBoolean("heatLatched", false)).decide(
            EdgeWorkerKt.edgePower(getTargetContext()), mode, prefs.getInt("minimum", 25),
            SystemClock.elapsedRealtime(), prefs.getBoolean("thermalReserve", false));
        ComputeProfile profile = ComputeProfile.Companion.from(getTargetContext());
        if (profile != null) decision = profile.apply(decision);
        if (!EdgePreferences.INSTANCE.active(getTargetContext()) || decision.getTier() < 3) {
            throw new IllegalStateException("EDGE policy declined accelerator qualification: " + decision.getReason());
        }
    }

    private static long measure(Interpreter engine, Object[] inputs, float[][] outputs, float[][] baseline) {
        Map<Integer, Object> result = Map.of(0, outputs);
        engine.runForMultipleInputsOutputs(inputs, result);
        long started = SystemClock.elapsedRealtimeNanos();
        for (int i = 0; i < 20; i++) {
            engine.runForMultipleInputsOutputs(inputs, result);
            if (baseline != null) {
                for (int row = 0; row < ROWS; row++) outputs[row][0] += baseline[row][0];
            }
        }
        return (SystemClock.elapsedRealtimeNanos() - started) / 20;
    }

    private void verifyCheckpoint(String stage) throws Exception {
        ContextWrapper isolated = new ContextWrapper(getTargetContext()) {
            @Override public File getNoBackupFilesDir() {
                return new File(super.getNoBackupFilesDir(), "edge-instrumentation");
            }

            @Override public SharedPreferences getSharedPreferences(String name, int mode) {
                return super.getSharedPreferences("edge_instrumentation", mode);
            }
        };
        EdgeRunner runner = new EdgeRunner(isolated);
        EdgeModel model = EdgeModel.INSTANCE;
        double[][] rows = {{.25, .5, .9, 41, 42}, {-.4, .4, .2, 30, 32}, {.8, .6, -.4, 49, 48}};
        double[] weights = model.initialize(802);
        if (stage.equals("save")) {
            for (int i = 0; i < 30; i++) model.step(rows, weights, .01, .02);
            JSONArray parameters = new JSONArray();
            for (double value : weights) parameters.put(value);
            Method save = EdgeRunner.class.getDeclaredMethod("save", JSONObject.class);
            save.setAccessible(true);
            save.invoke(runner, new JSONObject().put("steps", 30).put("weights", parameters));
        } else if (stage.equals("resume")) {
            Method load = EdgeRunner.class.getDeclaredMethod("load");
            load.setAccessible(true);
            JSONObject restored = (JSONObject) load.invoke(runner);
            if (restored.getInt("steps") != 30) throw new IllegalStateException("Wrong checkpoint step");
            JSONArray parameters = restored.getJSONArray("weights");
            double[] resumed = weights.clone();
            for (int i = 0; i < resumed.length; i++) resumed[i] = parameters.getDouble(i);
            for (int i = 0; i < 30; i++) model.step(rows, resumed, .01, .02);
            for (int i = 0; i < 60; i++) model.step(rows, weights, .01, .02);
            if (!java.util.Arrays.equals(weights, resumed)) throw new IllegalStateException("Checkpoint changed training");
        } else {
            throw new IllegalArgumentException("unknown checkpoint stage");
        }
    }

    private JSONArray genesisRouting(
        JSONArray cases,
        kotlin.jvm.functions.Function0<kotlin.Unit> guard
    ) throws Exception {

        JSONArray results = new JSONArray();

        String runId =
            java.util.UUID.randomUUID().toString();

        android.util.Log.i(
            "GhostGenesisRoute",
            runId + " BEGIN"
        );

        for (int index = 0;
             index < cases.length();
             index++) {

            guard.invoke();

            JSONObject item = cases.getJSONObject(index);

            double[][] rows =
                EdgeAcceleratorBenchmark.INSTANCE.parseRows(
                    item.getJSONArray("rows"));

            double[] weights =
                EdgeAcceleratorBenchmark.INSTANCE.parseWeights(
                    item.getJSONArray("weights"));

            int shape =
                rows.length <= 256 ? 256 :
                rows.length <= 1024 ? 1024 :
                rows.length <= 4096 ? 4096 : 16384;

            if (rows.length > shape) {
                throw new IllegalArgumentException(
                    "Research case exceeds graph capacity");
            }

            double[] reference =
                EdgeAcceleratorBenchmark.INSTANCE.cpu(
                    rows, weights);

            long[] cpuTimes = new long[5];

            for (int trial = 0; trial < 5; trial++) {

                long started =
                    SystemClock.elapsedRealtimeNanos();

                guard.invoke();

                double[] calculated =
                    EdgeAcceleratorBenchmark.INSTANCE.cpu(
                        rows, weights);

                guard.invoke();

                for (double value : calculated) {
                    if (!Double.isFinite(value))
                        throw new IllegalStateException(
                            "Nonfinite CPU prediction");
                }

                cpuTimes[trial] =
                    SystemClock.elapsedRealtimeNanos()
                    - started;
            }

            java.util.Arrays.sort(cpuTimes);

            long cpuMedian = cpuTimes[2];

            long cold = 0;
            long[] warm = new long[3];

            double maximumGap = 0;

            android.util.Log.i(
                "GhostGenesisRoute",
                runId + " CASE " + index + " BEGIN"
            );

            long cleanupStart = 0;

            try (EdgeHtpSession session =
                     new EdgeHtpSession(getTargetContext())) {

                for (int trial = 0; trial < 4; trial++) {

                    long started =
                        SystemClock.elapsedRealtimeNanos();

                    HtpSessionResult result =
                        session.execute(
                            rows, weights, shape, guard);

                    double gap =
                        EdgeAcceleratorBenchmark.INSTANCE.gap(
                            reference,
                            result.getBatch().getPredicted());

                    if (!Double.isFinite(gap)
                        || gap > 0.0005) {
                        throw new IllegalStateException(
                            "Accelerator parity failed");
                    }

                    if (result.getReused() != (trial > 0)) {
                        throw new IllegalStateException(
                            "Unexpected session reuse");
                    }

                    maximumGap =
                        Math.max(maximumGap, gap);

                    long elapsed =
                        SystemClock.elapsedRealtimeNanos()
                        - started;

                    if (trial == 0) cold = elapsed;
                    else warm[trial - 1] = elapsed;
                }

                cleanupStart =
                    SystemClock.elapsedRealtimeNanos();
            }

            long cleanupNs =
                SystemClock.elapsedRealtimeNanos()
                - cleanupStart;

            java.util.Arrays.sort(warm);

            long warmMedian = warm[1];

            // Use a 10 percent performance margin.
            double cpuBudget = cpuMedian * 0.9;

            Object breakEven = JSONObject.NULL;

            if (warmMedian < cpuBudget) {

                double required =
                    (cold + cleanupNs - warmMedian)
                    / (cpuBudget - warmMedian);

                breakEven =
                    Math.max(1L, (long)Math.ceil(required));
            }

            JSONObject receipt = new JSONObject()
                .put("run_id", runId)
                .put("source", item.getString("source"))
                .put("rows", rows.length)
                .put("shape", shape)
                .put("cpu_median_ns", cpuMedian)
                .put("htp_cold_verified_ns", cold)
                .put("htp_warm_verified_ns", warmMedian)
                .put("htp_cleanup_ns", cleanupNs)
                .put("maximum_disagreement", maximumGap)
                .put("break_even_batches", breakEven)
                .put("single_batch_preference",
                    cold + cleanupNs < cpuBudget
                        ? "HTP_CANDIDATE" : "CPU")
                .put("repeated_batch_preference",
                    warmMedian < cpuBudget
                        ? "HTP_CANDIDATE" : "CPU")
                .put("automatic_routing_enabled", false);

            results.put(receipt);

            android.util.Log.i(
                "GhostGenesisRoute",
                receipt.toString()
            );

            android.util.Log.i(
                "GhostGenesisRoute",
                runId + " CASE " + index + " END"
            );
        }

        android.util.Log.i(
            "GhostGenesisRoute",
            runId + " END"
        );

        return results;
    }
}
