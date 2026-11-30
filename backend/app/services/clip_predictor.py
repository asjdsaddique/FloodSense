import os, pickle, numpy as np, torch, torch.nn.functional as F, open_clip
from PIL import Image
import torchvision.transforms as T

class FloodPredictor:
    def __init__(self, pkl_path="flood_model.pkl", device=None):
        with open(pkl_path, "rb") as f: b = pickle.load(f)
        self.cfg = b["config"]; self.TXT = np.asarray(b["TXT"]); self.w = np.asarray(b["w"])
        self.a, self.b = float(b["a"]), float(b["b"])
        self.dev = device or ("cuda" if torch.cuda.is_available() else "cpu")
        m = open_clip.create_model(self.cfg["clip_arch"], pretrained=None)      # architecture only
        m.visual.load_state_dict(b["visual_state"]); self.m = m.to(self.dev).eval()
        self.fast = os.environ.get("IMAGE_TTA", "1") == "0"     # IMAGE_TTA=0: one view, no flip = about 4x faster, slightly less steady
        sz = self.cfg["size"]; bic = T.InterpolationMode.BICUBIC
        norm = [T.ToTensor(), T.Normalize(self.cfg["mean"], self.cfg["std"])]
        self.tfs = [T.Compose([T.Resize(sz, interpolation=bic), T.CenterCrop(sz)] + norm),
                    T.Compose([T.Resize((sz, sz), interpolation=bic)] + norm)]

    @torch.inference_mode()
    def predict(self, path_or_image):
        img = path_or_image if isinstance(path_or_image, Image.Image) else Image.open(path_or_image)
        img = img.convert("RGB")
        img.thumbnail((896, 896))                                # big phone photos are shrunk first: same answer, much faster
        x = torch.stack([tf(img) for tf in (self.tfs[:1] if self.fast else self.tfs)]).to(self.dev)
        f = self.m.encode_image(x).float()
        if not self.fast:
            f = f + self.m.encode_image(torch.flip(x, dims=[3])).float()
        f = F.normalize(f, dim=-1).mean(0).cpu().numpy(); f = f / np.linalg.norm(f)
        zs = self.cfg["scale"] * float(f @ (self.TXT[1] - self.TXT[0]))
        z = self.a * zs + float(f @ self.w) + self.b
        sg = lambda v: 1 / (1 + np.exp(-np.clip(v, -30, 30)))
        p, p_zs = sg(z), sg(zs); lo, hi = self.cfg["uncertain_band"]
        disagree = (p >= 0.5) != (p_zs >= 0.5)
        label = "uncertain" if (lo < p < hi or disagree) else ("flood" if p >= 0.5 else "non_flood")
        return dict(label=label, p_flood=round(float(p), 4), p_zero_shot=round(float(p_zs), 4), models_disagree=bool(disagree))
