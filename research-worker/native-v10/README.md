# GHOST V10 native thermal research

This directory contains the reference native search and campaign modules and the Pi-side verified agenda. The public worker installer uses the portable service and standard pairing flow in [the installation guide](../../docs/INSTALL.md).

The reference deployment combines these modules with its native service, trajectory library, Maxwell-compatible PTX, measured archive manifests, and existing inference and thermal governors. Do not copy a live state database, private archive or worker credential into a distribution. Compile native_search.cu for the intended architecture using a CUDA toolkit that supports it. The reference accelerator is a GTX TITAN X (compute capability 5.2). Python-only fallback availability depends on the individual research operation.
