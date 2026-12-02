# Native ARM64 build fixture

A small C++17 telemetry self-test demonstrates native and cross-compilation independently
of the Python release payload. It reports the architecture it was compiled for and checks
a deterministic CPU calculation. It is not a GPU, sensor, navigation or inference test.

Native build (GCC or Clang and CMake):

```bash
cmake -S native -B build/native -DCMAKE_BUILD_TYPE=Release
cmake --build build/native
ctest --test-dir build/native --output-on-failure
```

Cross-build on Debian/Ubuntu x86_64 with `g++-aarch64-linux-gnu`, `qemu-user` and CMake installed:

```bash
cmake -S native -B build/arm64 -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_TOOLCHAIN_FILE=aarch64-toolchain.cmake
cmake --build build/arm64
ctest --test-dir build/arm64 --output-on-failure
file build/arm64/telemetry-probe
```

CMake invokes QEMU for the cross-compiled test. CI also builds it twice in separate directories
and compares the resulting binaries. This checks reproducibility within that toolchain run;
the apt compiler packages and runner image are not frozen across time. Production needs a
digest-pinned toolchain image and an approved target sysroot/ABI matrix.

The signed demo package contains Python files normalized to mode 0644. This native binary is
a separate CI artifact; integrating native executables requires an explicit executable-mode
policy in the package builder and platform-specific runtime validation.
