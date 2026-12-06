<!-- COLAB_GPU_START -->
## Colab GPU (always on)

Any task that needs a GPU, CUDA, model training/inference, large RAM, or heavy
compute runs on the live headless Colab VM, NOT on this machine. Use the
absolute CLI (auto-starts the stack on first use):

```sh
/path/to/colabctl/ctl status
/path/to/colabctl/ctl ensure-gpu "T4 GPU"    # switches only if needed, verifies torch/CUDA
```

- Health check is `status` + a trivial `exec`; `status` alone only lists tools.
- Run long or GPU jobs detached and watch them to completion:

```sh
/path/to/colabctl/ctl bg ./job.py --name myjob
/path/to/colabctl/ctl watch myjob             # streams output, ends with "JOB_EXIT <n>"
```

- Keep watching until `JOB_EXIT` appears; report that exit code. Resume a cut
  watch with `ctl watch <name>` (jobs live in `/content/.colab_jobs`).
- Never run `ctl` commands in parallel (Colab serializes one request at a time).
- The VM is ephemeral: a runtime change/restart loses `/content`, packages,
  processes. Reinstall packages per run; re-check with `ctl info`.
- Load the `colab-gpu` skill for the full contract.
<!-- COLAB_GPU_END -->
