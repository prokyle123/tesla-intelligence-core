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
                if (v9.equals("research")) {
                    results=EdgeAcceleratorBenchmark.INSTANCE.research(getTargetContext(),inputs.getJSONArray("cases"),guard);
                    java.nio.file.Files.write(new File(getTargetContext().getFilesDir(),"edge-v9-receipt.json").toPath(),
                        results.toString().getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    report.putInt("measured_cases",results.length());
                } else if (v9.equals("cache")) {
                    results=EdgeAcceleratorBenchmark.INSTANCE.cacheProbe(getTargetContext(),rows,weights,guard);
                    report.putString("stream",results.toString()+"\n");
                } else {
                    results=EdgeAcceleratorBenchmark.INSTANCE.run(getTargetContext(),rows,weights,guard);
                    ComputeTelemetry.Companion.get(getTargetContext()).putRecord("edge-v9-calibration",
                        new JSONObject().put("batches",results).put("at",System.currentTimeMillis()));
                    report.putString("stream",results.toString()+"\n");
                }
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
}
