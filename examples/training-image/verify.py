"""Check that installing the project dependencies preserved the Dorbit base."""

from importlib.util import find_spec

import torch

if (torch.__version__, torch.version.cuda) != ("2.8.0+cu128", "12.8"):
    raise SystemExit("Extra dependencies changed PyTorch or CUDA")
if find_spec("mujoco_warp") is not None:
    import mujoco
    import mujoco_warp
    import warp

    versions = (mujoco.__version__, mujoco_warp.__version__, warp.__version__)
    if versions != ("4.2.0", "4.2.0", "1.20.1"):
        raise SystemExit("Extra dependencies changed MuJoCo or Warp")
