import argparse
import json
import os
from pathlib import Path


def arguments(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("seed", nargs="?", type=int, default=3)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--device", choices=["cuda", "cpu"], default="cuda")
    args = parser.parse_args(argv)
    if args.output is None:
        # Independent jobs each have task 0 in their own directory. Commands
        # on a multi-GPU node share one directory and have distinct indices.
        task = int(os.environ.get("DORBIT_TASK_INDEX", "0"))
        args.output = Path(f"result-{task}.json" if task else "result.json")
    return args


def main():
    args = arguments()
    import torch
    from torch import nn

    torch.manual_seed(args.seed)
    x = torch.randn(64, 4, device=args.device)
    y = x.sum(dim=1, keepdim=True)
    model = nn.Linear(4, 1, device=args.device)
    optimizer = torch.optim.SGD(model.parameters(), lr=0.1)

    def loss():
        return (model(x) - y).square().mean()

    before = loss().item()
    for step in range(20):
        optimizer.zero_grad()
        loss().backward()
        optimizer.step()
        if not step:
            if args.device == "cuda":
                torch.cuda.synchronize()
            print("DORBIT_FIRST_STEP_DONE", flush=True)
    after = loss().item()
    assert after < before
    result = {
        "seed": args.seed,
        "torch": torch.__version__,
        "cuda": torch.version.cuda,
        "gpu": torch.cuda.get_device_name() if args.device == "cuda" else None,
        "initial_loss": before,
        "final_loss": after,
    }
    args.output.write_text(json.dumps(result))
    print(result)


if __name__ == "__main__":
    main()
