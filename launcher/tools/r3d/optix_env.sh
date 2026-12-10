#!/bin/sh
# Sourced, not run: names the Linux driver's OptiX library, kept in ~/gpu/optix, that
# Dr.Jit loads under WSL 2 (README.md, "Reference on the GPU"). Where that folder has no
# library, as on native Linux, it sets nothing and Dr.Jit finds the driver's own.
if [ -f "$HOME/gpu/optix/libnvoptix.so.1" ]; then
    export DRJIT_LIBOPTIX_PATH=$HOME/gpu/optix/libnvoptix.so.1
    export LD_LIBRARY_PATH=$HOME/gpu/optix${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}
fi
