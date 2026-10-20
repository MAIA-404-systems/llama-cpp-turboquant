# Builds used by this campaign

The measured final CPU executable is `build-benchmark-new/bin/Release/llama-server.exe`, SHA256 `0990d86f310cbe9ad19d1343a6636529fbc8586a60aaae68a09b13fde497aedb`, version `10753 (e3f79a282)`. Later commits change the measurement protocol and documents only. Do not replace this executable while reproducing a saved plan: the benchmark checks its hash.

MSVC 19.43.34810.0, Visual Studio 2022 Build Tools, Release x64. The executable uses static project libraries, the native AVX2/FMA/F16C CPU path, CPU repacking and OpenMP. CUDA and Vulkan are disabled in this measured build. Native architecture detection supplies the AVX2 definitions even though the manual GGML_AVX2 cache switch is OFF. The VNNI experiment is a separate build and is not used in confirmation.

Equivalent CPU configuration in a fresh build directory:

```powershell
cmake -S . -B build-speed-release -G "Visual Studio 17 2022" -A x64 -DBUILD_SHARED_LIBS=OFF -DGGML_NATIVE=ON -DGGML_OPENMP=ON -DGGML_AVX_VNNI=OFF -DGGML_CUDA=OFF -DGGML_VULKAN=OFF -DLLAMA_BUILD_TESTS=ON -DLLAMA_BUILD_MTMD=OFF -DLLAMA_OPENSSL=OFF -DLLAMA_BUILD_UI=OFF
cmake --build build-speed-release --config Release --target llama-server --parallel 4 -- /nr:false
```

The frozen previous executable is `build-speed-evidence/baseline/llama-server.exe`, SHA256 `cba41d4d3f3dcd94b7b8d478519f81dacccc8e9c82519b7b7f4d3b8238bb24ba`. It contains the server code of codex/upgrades at `11d953afe` (its build version string is `da16785dc`). Source for a rebuild can be obtained from that local Git commit. Rebuilding with a different compiler, architecture, flags or build metadata need not reproduce the same file hash; use a new benchmark plan for rebuilt executables.

The final Vulkan-capable build is kept separately in `build-normal/bin/Release`. It uses shared libraries: copy the complete directory when moving it, not just the small llama-server.exe loader. It is not substituted for the CPU executable in the confirmation data. The local GPU is Intel integrated graphics; NVIDIA and AMD were not available for validation.

The final Vulkan build completed on 2026-10-20 with OpenMP enabled, version `10754 (e97764b89)`. The loader SHA256 is `c5b3e0d5f2a77e430f7fdb5214e34210225ee85c2124a04dcc0e5d46d5f4fca7`; its hash alone does not identify the implementation DLLs. The [build manifest](validation/final-builds.json) records every adjacent DLL, the server source hash, build settings and both executable versions. `llama-bench` was also rebuilt. Device enumeration detects `Vulkan0: Intel(R) Graphics`.

```powershell
cmake -S . -B build-normal -DGGML_OPENMP=ON
cmake --build build-normal --config Release --target llama-server llama-bench --parallel 4 -- /nr:false
```

These commands update the existing Vulkan configuration; use the manifest for its full configuration. The CPU and Vulkan smoke tests are archived under `validation/`. They use two pairs only and establish no speed claim. CPU TurboQuant checks compare old and new servers using the same q8_0/turbo3 cache configuration. Vulkan checks compare CPU and GPU execution of the final Vulkan build; outputs are stable within each backend but differ between them.

No compiled executable or GGUF is committed to Git. All commits remain local; no push is performed.
