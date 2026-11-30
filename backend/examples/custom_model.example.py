"""Only needed if YOUR CNN is a hand-written class (not torchvision's ResNet / EfficientNet / MobileNet ...).

1) copy this file to backend/custom_model.py
2) paste your nn.Module class from the notebook, keep the same class name
3) make build_model() return an UNtrained instance of it
4) restart the backend

If you saved the whole model with torch.save(model, ...) the loader will also look for your class here by name.
"""
import torch
from torch import nn


class FloodCNN(nn.Module):          # <- replace with your own class
    def __init__(self, n_classes: int = 2):
        super().__init__()
        self.features = nn.Sequential(nn.Conv2d(3, 16, 3, padding=1), nn.ReLU(), nn.AdaptiveAvgPool2d(1))
        self.fc = nn.Linear(16, n_classes)

    def forward(self, x):
        return self.fc(self.features(x).flatten(1))


def build_model():
    return FloodCNN()
