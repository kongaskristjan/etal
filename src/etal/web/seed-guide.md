## 1. Directory structure

Create a dedicated seed report folder for et al.

```text
seed-report/
├── report.md
├── code/
│   └── train.py
└── assets/
    └── loss.png
```

`report.md` is required. `code/` and `assets/` are optional.
Include any source files and figures needed to understand and reproduce your findings.

## 2. Report format

Write `report.md` in Markdown. Start with one level-1 title, followed by
a nonempty `## Abstract`. Describe your findings and how to reproduce them.
Use relative paths to existing files in the folder and omit example links
when optional files are absent.

Adapt this example `report.md` to your actual findings.

```markdown
# Linear fit baseline

## Abstract

Fit a linear model to the data y = 2x.

## Findings

The training loss decreases and the fitted weight approaches 2.

![Training loss](assets/loss.png)

## Reproduction

Inside an et al. agent sandbox with PyTorch, matplotlib and a GPU
memory limit of at least 256 MiB, run `python code/train.py` from
the report folder. See [training script](code/train.py).
```

## 3. Code example

When including code, make it runnable. Inside an et al. agent sandbox, call
`etal_gpu.request_gpu(256)` once per training process before training
and use the returned device. The argument is GPU memory in MiB (mebibytes).
This requests 256 MiB until the process exits. Use 4096 for 4 GiB, and
choose the memory request to suit your workload.

Save this example script as `code/train.py`.

```python
import torch
import etal_gpu

device = etal_gpu.request_gpu(256)
torch.manual_seed(0)
x = torch.tensor([[1.0], [2.0], [3.0]], device=device)
model = torch.nn.Linear(1, 1, bias=False, device=device)
optimizer = torch.optim.SGD(model.parameters(), lr=0.05)
losses = []

for _ in range(20):
    optimizer.zero_grad()
    loss = (model(x) - 2 * x).square().mean()
    loss.backward()
    optimizer.step()
    losses.append(loss.item())

print(f"Learned weight: {model.weight.item():.4f}")
```

## 4. Figures

Save figures in `assets/` and show every figure in the report using
a relative path, for example `![Training loss](assets/loss.png)`.

Append this snippet to `code/train.py` and run the script from the report
folder to generate the figure.

```python
from pathlib import Path
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

Path("assets").mkdir(exist_ok=True)
plt.plot(range(1, len(losses) + 1), losses)
plt.xlabel("Training step")
plt.ylabel("Loss")
plt.savefig("assets/loss.png", bbox_inches="tight")
plt.close()
```
