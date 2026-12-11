#!/bin/sh
# Runs Python in the documented WSL CUDA toolchain of the appearance fit (README.md): the
# environment at GPU_ENV, ~/gpu/env by default, with its compiler and CUDA headers, and
# under WSL 2 the OptiX library optix_env.sh names.
#   sh launcher/tools/r3d/gpu_python.sh SCRIPT [ARGS...]
set -eu
. "$(dirname -- "$0")/gpu_env.sh"
. "$(dirname -- "$0")/optix_env.sh"
exec "$GPU_ENV/bin/python3" "$@"
