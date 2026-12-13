# Third-party components

Tesla Intelligence Core is released under the [MIT License](../LICENSE). The release archive contains project source and rendered documentation images. Dependency packages and locally installed binaries and weights retain their own terms.

| Component | Role | License upstream |
|---|---|---|
| Flask | Pi dashboard and API | [BSD-3-Clause](https://github.com/pallets/flask/blob/main/LICENSE.txt) |
| NumPy | Numerical computation | [BSD-3-Clause](https://github.com/numpy/numpy/blob/main/LICENSE.txt) |
| scikit-learn | Baseline learning models | [BSD-3-Clause](https://github.com/scikit-learn/scikit-learn/blob/main/COPYING) |
| joblib | Local model serialization | [BSD-3-Clause](https://github.com/joblib/joblib/blob/main/LICENSE.txt) |
| PyTorch | Neural forecasting | [BSD-3-Clause and third-party notices](https://github.com/pytorch/pytorch/blob/main/LICENSE) |
| Eclipse Paho MQTT | Optional TeslaMate input | [EPL-2.0 or EDL-1.0](https://github.com/eclipse-paho/paho.mqtt.python/blob/master/LICENSE.txt) |
| llama.cpp | Optional locally installed inference runtime | [MIT](https://github.com/ggml-org/llama.cpp/blob/master/LICENSE) |

The Android build redistributes the Gradle 8.9 wrapper under the [Apache License 2.0](https://github.com/gradle/gradle/blob/v8.9.0/LICENSE).

NVIDIA drivers and CUDA are separately installed under NVIDIA terms. For GGUF, Qwen, or other optional model files, review the license and provenance of the specific artifact you install. This release does not redistribute weights, GPU drivers, or an inference binary. The generated PTX source used by the research worker is part of the project source.

## GHOST V10 phone APK

In Preview 8, the phone APK carries the runtime AAR's Qualcomm Technologies AI Stack License and notice file and the delegate AAR's Qualcomm Innovation Center AI Model Hub License under `assets/third-party/qualcomm/`. Both licenses cover object code incorporated into an application under their respective terms. Gradle acquires the AARs from Maven Central for local builds.

The phone app incorporates Qualcomm QNN Runtime and QNN Delegate for LiteRT 2.34.0 as object code inside the APK. They remain subject to the vendor?s [AI Model Hub License](https://softwarecenter.qualcomm.com/api/download/software/licenses/ai_model_hub/v1/LICENSE.pdf) and retain their vendor notices. The project MIT license applies to project source rather than the incorporated vendor binaries. AndroidX, Kotlin, LiteRT, and Google Play Services Wearable are declared in the mobile Gradle source.
