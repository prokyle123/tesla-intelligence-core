#include <android/NeuralNetworks.h>
#include <dlfcn.h>
#include <jni.h>

#include <array>
#include <cstdint>
#include <string>

namespace {
struct Runtime {
    void* library = dlopen("libneuralnetworks.so", RTLD_NOW | RTLD_LOCAL);
    ~Runtime() { if (library) dlclose(library); }
    template<typename Function> Function load(const char* name) {
        return library ? reinterpret_cast<Function>(dlsym(library, name)) : nullptr;
    }
};
}

extern "C" JNIEXPORT jstring JNICALL
Java_com_ghost_winter_phone_EdgeNnapi_enumerate(JNIEnv* env, jobject) {
    Runtime runtime;
    const auto count = runtime.load<int(*)(uint32_t*)>("ANeuralNetworks_getDeviceCount");
    const auto device = runtime.load<int(*)(uint32_t, ANeuralNetworksDevice**)>("ANeuralNetworks_getDevice");
    const auto name = runtime.load<int(*)(const ANeuralNetworksDevice*, const char**)>("ANeuralNetworksDevice_getName");
    const auto type = runtime.load<int(*)(const ANeuralNetworksDevice*, int32_t*)>("ANeuralNetworksDevice_getType");
    const auto level = runtime.load<int(*)(const ANeuralNetworksDevice*, int64_t*)>("ANeuralNetworksDevice_getFeatureLevel");
    uint32_t size = 0;
    if (!count || !device || !name || !type || !level || count(&size) != ANEURALNETWORKS_NO_ERROR) {
        return env->NewStringUTF("runtime enumeration unavailable");
    }
    std::string output;
    for (uint32_t n = 0; n < size; ++n) {
        ANeuralNetworksDevice* entry = nullptr;
        const char* label = nullptr;
        int32_t kind = -1;
        int64_t feature = -1;
        if (device(n, &entry) || name(entry, &label) || type(entry, &kind) || level(entry, &feature)) continue;
        if (!output.empty()) output += ", ";
        output += label;
        constexpr std::array kinds{"unknown", "other", "CPU", "GPU", "accelerator"};
        output += std::string("(") + (kind >= 0 && kind < int(kinds.size()) ? kinds[kind] : "unknown")
                + ",FL" + std::to_string(feature) + ")";
    }
    return env->NewStringUTF(output.empty() ? "no NNAPI devices" : output.c_str());
}
