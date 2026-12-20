"""Fit a one-weight linear model in an et al. agent sandbox."""

import torch
from etal_gpu import request_gpu

device = request_gpu(256)
torch.manual_seed(0)
x = torch.tensor([[1.0], [2.0], [3.0]], device=device)
model = torch.nn.Linear(1, 1, bias=False, device=device)
optimizer = torch.optim.SGD(model.parameters(), lr=0.05)

for _ in range(20):
    optimizer.zero_grad()
    loss = (model(x) - 2 * x).square().mean()
    loss.backward()
    optimizer.step()

print(f"Learned weight: {model.weight.item():.4f}")
