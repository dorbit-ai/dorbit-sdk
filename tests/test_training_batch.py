"""Exercise the example through the SDK without an API key, GPUs or PyTorch."""

import base64
import hashlib
import json
import runpy
from pathlib import Path
from uuid import uuid4

import pytest

from dorbit import Client

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
BATCH = runpy.run_path(str(EXAMPLES / "training_batch.py"))
TRAIN = runpy.run_path(str(EXAMPLES / "training-project" / "train.py"))


@pytest.mark.parametrize(
    "mode,gpus,parallel", [("shared", 1, 1), ("parallel", 1, 2), ("dual", 2, 1)]
)
def test_two_seeds_one_run_with_unambiguous_outputs(
    monkeypatch, capsys, mode, gpus, parallel
):
    uid = str(uuid4())
    path = f"/runs/{uid}"
    previews, submissions, preparations = [], [], []
    files = []

    def request(self, method, route, statuses, *, body=None):
        if (method, route) == ("POST", "/runs/preview"):
            previews.append(body)
            return {"dry_run": True}
        if (method, route) == ("POST", path + "/prepare"):
            preparations.append(body)
            return {"missing": []}  # Same owner's retained project.
        if (method, route) == ("PUT", path):
            submissions.append(body)
            return {"id": uid}
        if (method, route) == ("GET", path):
            return {
                "id": uid,
                "state": "completed",
                "items": [
                    {
                        "state": "completed",
                        "outputs": {
                            key: {
                                "size": len(data),
                                "sha256": hashlib.sha256(data).hexdigest(),
                            }
                            for key, data in job.items()
                        },
                    }
                    for job in files
                ],
            }
        assert method == "GET" and route.startswith(path + "/outputs/")
        index = int(route.rsplit("/", 1)[1])
        return {
            "files": {
                key: {"data": base64.b64encode(data).decode()}
                for key, data in files[index].items()
            }
        }

    monkeypatch.setattr(Client, "_request", request)
    monkeypatch.setenv("DORBIT_API_KEY", "fixture")
    BATCH["main"](["preview", mode, "--seeds", "7", "11"])
    assert len(previews) == 1 and not preparations and not submissions
    BATCH["main"](["submit", mode, uid, "--seeds", "7", "11"])
    assert submissions == previews
    (spec,) = submissions
    assert spec["gpu_count"] == gpus and spec["max_parallel"] == parallel
    assert preparations == [{"inputs": spec["inputs"]}]
    assert [part["path"] for part in spec["inputs"]] == ["train.py"]
    assert len(spec["commands"]) == 2 and spec["setup_command"]

    # Mirror the worker's task indexing. Each single-GPU job has its own root.
    setup = str(uuid4()).encode()
    for index, command in enumerate(spec["commands"]):
        task = index if gpus == 2 else 0
        if not task:
            files.append({"setup-id.txt": setup})
        monkeypatch.setenv("DORBIT_TASK_INDEX", str(task))
        args = TRAIN["arguments"](command[3:])
        assert args.device == "cuda" and str(args.output) not in files[-1]
        files[-1][str(args.output)] = json.dumps({"seed": args.seed}).encode()
    assert all(set(job) == set(spec["outputs"]) for job in files)

    capsys.readouterr()
    BATCH["main"](["results", uid])
    report = capsys.readouterr().out
    assert report.count('"seed": 7') == report.count('"seed": 11') == 1
    assert len(submissions) == 1


def test_single_train_command_and_explicit_paths_keep_their_defaults(monkeypatch):
    monkeypatch.delenv("DORBIT_TASK_INDEX", raising=False)
    assert TRAIN["arguments"]([]).output == Path("result.json")
    monkeypatch.setenv("DORBIT_TASK_INDEX", "1")
    assert TRAIN["arguments"](["2", "--output", "b.json"]).output == Path("b.json")
    assert TRAIN["arguments"](["--device", "cpu"]).device == "cpu"


def test_local_smoke_outputs_are_excluded_from_subsequent_uploads(tmp_path):
    for name in ["train.py", ".dorbitignore"]:
        (tmp_path / name).write_bytes((BATCH["PROJECT"] / name).read_bytes())
    for name in ["result.json", "result-1.json", "setup-id.txt"]:
        (tmp_path / name).write_text("old output")
    runs = Client("https://example.invalid", "fixture").runs
    assert runs.preview_files(tmp_path)["included"] == ["train.py"]
