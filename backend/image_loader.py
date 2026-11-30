"""Loads YOUR OWN flood CNN, whatever shape the .pkl / .pt / .pth file has.

Why this exists: the old loader only understood one bundle layout
    {"state_dict": ..., "class_names": [...], "img_size": .., "mean": .., "std": ..}
and crashed with  KeyError: 'class_names'  as soon as you dropped in a different file. This loader accepts:

  * a dict bundle with ANY of the usual key names (state_dict / model_state_dict / weights / model ...,
    class_names / classes / labels / idx_to_class / class_to_idx ...), keys that are missing get safe defaults
  * a whole pickled torch.nn.Module  (torch.save(model) or pickle.dump(model))
  * a bare state_dict (architecture is detected from the weight names: ResNet 18/34/50/101/152, EfficientNet-B0..B3,
    MobileNet V2 / V3, DenseNet121, VGG16 ...)
  * a TorchScript file
  * a custom CNN class defined in your notebook: put the class in  backend/custom_model.py  and it is found automatically

Defaults when the file does not say: classes = ["Non_Flood", "Flood"] (index 1 = Flood), 224 px, ImageNet mean/std.
Override with  models/flood_image_config.json, e.g. {"class_names": ["Flood", "Non_Flood"], "img_size": 128}.
"""
from __future__ import annotations

import io
import json
import pickle
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np

DEFAULT_CLASSES = ["Non_Flood", "Flood"]
IMAGENET_MEAN = [0.485, 0.456, 0.406]
IMAGENET_STD = [0.229, 0.224, 0.225]

STATE_KEYS = ("state_dict", "model_state_dict", "model_state", "net_state_dict", "weights", "params", "model", "net", "network", "cnn", "best_model", "checkpoint")
CLASS_KEYS = ("class_names", "classes", "class_labels", "labels", "label_names", "target_names", "names", "idx_to_class", "class_to_idx", "label_map", "id2label", "label2id")
SIZE_KEYS = ("img_size", "image_size", "input_size", "size", "img_dim", "resize", "IMG_SIZE")
MEAN_KEYS = ("mean", "norm_mean", "normalize_mean", "MEAN")
STD_KEYS = ("std", "norm_std", "normalize_std", "STD")


class ModelLoadError(Exception):
    pass


def is_flood_name(name: str) -> bool:
    n = str(name).strip().lower().replace("-", "_").replace(" ", "_")
    if re.match(r"^(non|no|not|dry|normal|safe|clear)[_]?", n):
        return False
    return "flood" in n or n in ("1", "yes", "true", "positive", "wet", "water")


def _torch():
    import torch
    return torch


# --------------------------------------------------------------------------- reading the file
def _read_object(path: Path) -> Any:
    torch = _torch()
    errors: List[str] = []

    # 1) TorchScript
    try:
        return torch.jit.load(str(path), map_location="cpu")
    except Exception as e:  # noqa: BLE001
        errors.append(f"torchscript: {type(e).__name__}")

    # 2) torch.save (zip) files, also when they are named .pkl
    try:
        return torch.load(str(path), map_location="cpu", weights_only=False)
    except ModuleNotFoundError:
        raise
    except Exception as e:  # noqa: BLE001
        if "Can't get attribute" in str(e) or "AttributeError" in type(e).__name__:
            raise _custom_class_help(e)
        errors.append(f"torch.load: {type(e).__name__}")

    # 3) plain pickle with tensors remapped to CPU (files written on a GPU machine)
    class CpuUnpickler(pickle.Unpickler):
        def find_class(self, module: str, name: str):
            if module == "torch.storage" and name == "_load_from_bytes":
                return lambda b: torch.load(io.BytesIO(b), map_location="cpu", weights_only=False)
            if module == "__main__":                         # classes that were defined inside the notebook
                try:
                    import custom_model  # backend/custom_model.py (optional)
                    if hasattr(custom_model, name):
                        return getattr(custom_model, name)
                except ImportError:
                    pass
            return super().find_class(module, name)

    try:
        with open(path, "rb") as fh:
            return CpuUnpickler(fh).load()
    except (AttributeError, ModuleNotFoundError) as e:
        raise _custom_class_help(e)
    except Exception as e:  # noqa: BLE001
        errors.append(f"pickle: {type(e).__name__}: {e}")

    # 4) joblib
    try:
        import joblib
        return joblib.load(str(path))
    except Exception as e:  # noqa: BLE001
        errors.append(f"joblib: {type(e).__name__}")
    raise ModelLoadError(f"Could not read {path.name} as a PyTorch file ({'; '.join(errors)}).")


def _custom_class_help(e: Exception) -> ModelLoadError:
    m = re.search(r"attribute '([^']+)'", str(e))
    cls = m.group(1) if m else "YourModelClass"
    return ModelLoadError(
        f"The file contains your own class '{cls}' that was defined in the notebook, so Python cannot rebuild it. Fix (pick one): "
        f"(A) copy the class '{cls}' into backend/custom_model.py and restart, or "
        f"(B) in your notebook save only the weights: torch.save({{'state_dict': model.state_dict(), 'class_names': ['Non_Flood','Flood']}}, 'flood_image_model.pkl')."
    )


# --------------------------------------------------------------------------- pick things out of the bundle
def _first(d: dict, keys) -> Any:
    for k in keys:
        if k in d and d[k] is not None:
            return d[k]
    low = {str(k).lower(): v for k, v in d.items()}
    for k in keys:
        if k.lower() in low and low[k.lower()] is not None:
            return low[k.lower()]
    return None


def _as_classes(v: Any) -> Optional[List[str]]:
    if v is None:
        return None
    if isinstance(v, dict):
        if all(isinstance(x, int) or (isinstance(x, str) and x.isdigit()) for x in v.keys()):       # idx_to_class
            return [str(v[k]) for k in sorted(v, key=lambda z: int(z))]
        if all(isinstance(x, int) for x in v.values()):                                            # class_to_idx
            return [k for k, _ in sorted(v.items(), key=lambda kv: kv[1])]
        return None
    if isinstance(v, (list, tuple, np.ndarray)):
        return [str(x) for x in v]
    return None


def _is_state_dict(d: Any) -> bool:
    if not isinstance(d, dict) or not d:
        return False
    vals = list(d.values())
    return all(hasattr(v, "shape") for v in vals) and any(str(k).endswith((".weight", ".bias")) for k in d)


def _strip_prefix(sd: dict) -> dict:
    out = dict(sd)
    for p in ("module.", "model.", "net.", "backbone."):
        if out and all(str(k).startswith(p) for k in out):
            out = {k[len(p):]: v for k, v in out.items()}
    return out


def _find_state_dict(obj: Any) -> Optional[dict]:
    if _is_state_dict(obj):
        return _strip_prefix(obj)
    if isinstance(obj, dict):
        for k in STATE_KEYS:
            v = _first(obj, (k,))
            if _is_state_dict(v):
                return _strip_prefix(v)
        for v in obj.values():
            if _is_state_dict(v):
                return _strip_prefix(v)
    return None


def _find_module(obj: Any):
    torch = _torch()
    if isinstance(obj, torch.nn.Module):
        return obj
    if isinstance(obj, dict):
        for k in STATE_KEYS:
            v = _first(obj, (k,))
            if isinstance(v, torch.nn.Module):
                return v
        for v in obj.values():
            if isinstance(v, torch.nn.Module):
                return v
    return None


# --------------------------------------------------------------------------- architecture detection for bare weights
def _num_classes(sd: dict) -> int:
    last = None
    for k, v in sd.items():
        if str(k).endswith(".weight") and getattr(v, "ndim", 0) == 2 and any(t in str(k) for t in ("fc", "classifier", "head", "linear", "out")):
            last = v.shape[0]
    if last is None:
        for k, v in sd.items():
            if str(k).endswith(".weight") and getattr(v, "ndim", 0) == 2:
                last = v.shape[0]
    return int(last or 2)


def _candidates(sd: dict):
    """Yield (name, builder) for every torchvision architecture whose parameter names plausibly match."""
    from torchvision import models as M
    keys = set(sd.keys())
    n = _num_classes(sd)
    yield_list = []
    if "conv1.weight" in keys and any(k.startswith("layer1.") for k in keys):
        blocks = [len({k.split(".")[1] for k in keys if k.startswith(f"layer{i}.")}) for i in (1, 2, 3, 4)]
        bott = "layer1.0.conv3.weight" in keys
        table = {(2, 2, 2, 2): ["resnet18"], (3, 4, 6, 3): ["resnet50"] if bott else ["resnet34"], (3, 4, 23, 3): ["resnet101"], (3, 8, 36, 3): ["resnet152"]}
        for nm in table.get(tuple(blocks), ["resnet18", "resnet34", "resnet50"]):
            yield_list.append((nm, lambda nm=nm: getattr(M, nm)(weights=None), "fc"))
    if any(k.startswith("features.") for k in keys):
        for nm in ("efficientnet_b0", "efficientnet_b1", "efficientnet_b2", "efficientnet_b3", "mobilenet_v3_small", "mobilenet_v3_large",
                   "mobilenet_v2", "densenet121", "vgg16", "vgg11", "vgg19", "convnext_tiny", "regnet_y_400mf", "shufflenet_v2_x1_0"):
            if hasattr(M, nm):
                yield_list.append((nm, lambda nm=nm: getattr(M, nm)(weights=None), "classifier"))
    for nm in ("shufflenet_v2_x1_0", "mnasnet1_0", "googlenet", "inception_v3"):
        if hasattr(M, nm) and "features." not in " ".join(list(keys)[:3]):
            yield_list.append((nm, lambda nm=nm: getattr(M, nm)(weights=None, aux_logits=False, init_weights=False) if nm in ("googlenet", "inception_v3") else getattr(M, nm)(weights=None), "fc"))
    return n, yield_list


def _set_head(model, n: int, variant: str):
    """Replace the last Linear layer with n outputs. variant: 'plain' Linear, 'drop' Sequential(Dropout, Linear)."""
    from torch import nn

    def mk(in_f: int):
        return nn.Linear(in_f, n) if variant == "plain" else nn.Sequential(nn.Dropout(0.3), nn.Linear(in_f, n))

    if hasattr(model, "fc") and isinstance(model.fc, nn.Linear):
        model.fc = mk(model.fc.in_features)
    elif hasattr(model, "classifier"):
        c = model.classifier
        if isinstance(c, nn.Linear):
            model.classifier = mk(c.in_features)
        elif isinstance(c, nn.Sequential):
            idx = max(i for i, m in enumerate(c) if isinstance(m, nn.Linear))
            c[idx] = nn.Linear(c[idx].in_features, n)
            if variant == "drop" and idx == len(c) - 1 and not isinstance(c[idx - 1] if idx else None, nn.Dropout):
                pass
    return model


def _build_from_state(sd: dict):
    torch = _torch()
    n, cands = _candidates(sd)
    tried = []
    for name, build, _ in cands:
        for variant in ("plain", "drop"):
            try:
                m = _set_head(build(), n, variant)
                m.load_state_dict(sd, strict=True)
                m.eval()
                return m, name
            except Exception as e:  # noqa: BLE001
                tried.append(f"{name}/{variant}")
                continue
    # custom architecture written by the user
    try:
        import custom_model  # backend/custom_model.py
        for attr in ("build_model", "FloodCNN", "CNN", "Net", "Model"):
            if hasattr(custom_model, attr):
                m = getattr(custom_model, attr)()
                m.load_state_dict(sd, strict=True)
                m.eval()
                return m, f"custom_model.{attr}"
    except ImportError:
        pass
    sample = ", ".join(list(sd.keys())[:4])
    raise ModelLoadError(
        "The file holds weights ({}...) for an architecture I could not recognise. Fix (pick one): (A) put your model class in "
        "backend/custom_model.py (a function build_model() or a class named FloodCNN) and restart; or (B) save the whole model in the notebook: "
        "torch.save(model, 'flood_image_model.pkl').".format(sample)
    )


# --------------------------------------------------------------------------- the model wrapper
class ImageModel:
    def __init__(self, module, arch: str, classes: List[str], img_size: int, mean, std, source: Path, notes: List[str], resize_mode: str):
        torch = _torch()
        from torchvision import transforms
        self.module, self.arch, self.classes = module, arch, classes
        self.img_size, self.source, self.notes = img_size, source, notes
        if resize_mode == "crop":
            core = [transforms.Resize(int(img_size * 1.15)), transforms.CenterCrop(img_size)]
        else:
            core = [transforms.Resize((img_size, img_size))]
        self.tf = transforms.Compose(core + [transforms.ToTensor(), transforms.Normalize(mean, std)])
        self.mean, self.std = mean, std
        self.flood_idx = [i for i, c in enumerate(classes) if is_flood_name(c)]

    def predict(self, img) -> Dict[str, Any]:
        torch = _torch()
        x = self.tf(img.convert("RGB")).unsqueeze(0)
        with torch.no_grad():
            out = self.module(x)
            if isinstance(out, (tuple, list)):
                out = out[0]
            if hasattr(out, "logits"):
                out = out.logits
            out = out.detach().float().cpu().reshape(-1)
        if out.numel() == 1:                                       # single sigmoid / logit output
            v = float(out[0])
            p = v if 0.0 <= v <= 1.0 else float(1 / (1 + np.exp(-np.clip(v, -30, 30))))
            probs = {"Non_Flood": 1 - p, "Flood": p}
        else:
            s = float(out.sum())
            pr = out.tolist() if (all(0 <= float(z) <= 1 for z in out) and abs(s - 1.0) < 1e-3) else torch.softmax(out, dim=0).tolist()
            if len(pr) == 2 and not self.flood_idx:
                self.flood_idx = [1]
            p_flood = float(sum(pr[i] for i in self.flood_idx if i < len(pr)))
            probs = {c: float(p) for c, p in zip(self.classes, pr)} if len(pr) == len(self.classes) else {f"class_{i}": float(p) for i, p in enumerate(pr)}
            probs = {"Non_Flood": 1 - p_flood, "Flood": p_flood} if len(pr) != 2 or set(probs) != {"Non_Flood", "Flood"} else probs
        p_flood = float(probs["Flood"])
        return {"p_flood": p_flood, "probabilities": probs}

    def describe(self) -> Dict[str, Any]:
        return {"file": self.source.name, "arch": self.arch, "classes": self.classes, "flood_class_index": self.flood_idx,
                "img_size": self.img_size, "mean": list(self.mean), "std": list(self.std), "notes": self.notes}


def load_image_model(path: Path) -> ImageModel:
    torch = _torch()
    path = Path(path)
    obj = _read_object(path)
    notes: List[str] = []
    meta: dict = obj if isinstance(obj, dict) else {}
    cfg_file = path.parent / "flood_image_config.json"
    cfg = json.loads(cfg_file.read_text()) if cfg_file.exists() else {}

    module = _find_module(obj)
    arch = type(module).__name__ if module is not None else ""
    if module is None:
        sd = _find_state_dict(obj)
        if sd is None:
            keys = list(meta.keys())[:12] if meta else [type(obj).__name__]
            raise ModelLoadError(f"{path.name} does not contain a PyTorch model or weights. It contains: {keys}. "
                                 "Save your trained CNN with torch.save(model, 'flood_image_model.pkl') or torch.save({'state_dict': model.state_dict()}, ...).")
        module, arch = _build_from_state(sd)
        notes.append(f"architecture detected from weights: {arch}")
    module.eval()

    size = cfg.get("img_size") or _first(meta, SIZE_KEYS) or 224
    if isinstance(size, (list, tuple)):
        size = size[-1]
    try:
        size = int(size)
    except Exception:  # noqa: BLE001
        size = 224
    mean = list(cfg.get("mean") or _first(meta, MEAN_KEYS) or IMAGENET_MEAN)
    std = list(cfg.get("std") or _first(meta, STD_KEYS) or IMAGENET_STD)
    mode = cfg.get("resize_mode") or ("crop" if _first(meta, SIZE_KEYS) else "squash")

    # how many outputs does the network really have? (a dummy forward pass is the only reliable way)
    n_out = None
    try:
        with torch.no_grad():
            o = module(torch.zeros(1, 3, size, size))
            o = o[0] if isinstance(o, (tuple, list)) else o
            o = o.logits if hasattr(o, "logits") else o
            n_out = int(o.reshape(-1).numel())
    except Exception as e:  # noqa: BLE001
        notes.append(f"could not probe the output size ({type(e).__name__}); if predictions fail set img_size in models/flood_image_config.json")

    classes = _as_classes(cfg.get("class_names")) or _as_classes(_first(meta, CLASS_KEYS))
    if classes is None:
        classes = _as_classes(getattr(module, "class_names", None)) or _as_classes(getattr(module, "classes", None))
    if classes is None:
        classes = list(DEFAULT_CLASSES)
        notes.append("class names are not stored in the file, assumed ['Non_Flood', 'Flood'] (index 1 = Flood). "
                     "Override in models/flood_image_config.json if your order is different.")
    if n_out and n_out > 1 and n_out != len(classes):
        notes.append(f"file lists {len(classes)} classes but the model has {n_out} outputs; using generic names")
        classes = list(DEFAULT_CLASSES) if n_out == 2 else [f"class_{i}" for i in range(n_out)]
    if (n_out in (1, 2)) and not any(is_flood_name(c) for c in classes):
        classes = list(DEFAULT_CLASSES)
        notes.append("class names did not say which one is Flood, assumed index 1 = Flood")
    return ImageModel(module, arch, classes, size, mean, std, path, notes, mode)


CANDIDATE_NAMES = ["flood_image_model.pkl", "flood_cnn_model.pkl", "flood_cnn.pkl", "cnn_model.pkl", "cnn.pkl", "flood_image_model.pt", "flood_image_model.pth",
                   "flood_cnn.pt", "flood_cnn.pth", "cnn_model.pt", "cnn_model.pth", "model.pt", "model.pth"]


def find_image_model_file(models_dir: Path) -> Optional[Path]:
    for n in CANDIDATE_NAMES:
        p = models_dir / n
        if p.exists():
            return p
    for pat in ("*cnn*.pkl", "*image*.pkl", "*.pt", "*.pth"):
        for p in sorted(models_dir.glob(pat)):
            if p.name not in ("risk_model.pkl", "flood_model.pkl"):
                return p
    return None
