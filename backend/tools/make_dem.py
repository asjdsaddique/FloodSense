"""Turn a real elevation file into backend/data/dem/pilot_dem.npy (80 x 80, metres) for the digital twin.

Accepts: SRTM .hgt (no extra packages), ESRI ASCII grid .asc, .npy, or a GeoTIFF .tif (needs `pip install rasterio`).
Usage:   python tools/make_dem.py SRTM_N27E068.hgt
Download one free tile: Copernicus GLO-30 (OpenTopography) or SRTM (earthexplorer.usgs.gov); Sukkur is N27 E068.
After running, restart the backend: /api/twin shows "real DEM (pilot_dem.npy)"."""
import json, math, sys
from pathlib import Path
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services import digital_twin as twin

B, N = twin.BOUNDS, twin.N


def bilinear(a: np.ndarray, lat_top, lon_left, dlat, dlon) -> np.ndarray:
    """Sample array `a` (row 0 = north) on the twin's N x N grid. dlat/dlon = cell size in degrees."""
    out = np.zeros((N, N), "float32")
    for r in range(N):
        lat = B["north"] - (r + 0.5) / N * (B["north"] - B["south"])
        y = (lat_top - lat) / dlat - 0.5
        y0 = int(np.clip(math.floor(y), 0, a.shape[0] - 2)); fy = float(np.clip(y - y0, 0, 1))
        for c in range(N):
            lon = B["west"] + (c + 0.5) / N * (B["east"] - B["west"])
            x = (lon - lon_left) / dlon - 0.5
            x0 = int(np.clip(math.floor(x), 0, a.shape[1] - 2)); fx = float(np.clip(x - x0, 0, 1))
            out[r, c] = (a[y0, x0] * (1 - fx) * (1 - fy) + a[y0, x0 + 1] * fx * (1 - fy) + a[y0 + 1, x0] * (1 - fx) * fy + a[y0 + 1, x0 + 1] * fx * fy)
    return out


def load(path: Path):
    ext = path.suffix.lower()
    if ext == ".hgt":
        raw = np.fromfile(path, dtype=">i2"); n = int(round(math.sqrt(raw.size)))
        a = raw.reshape(n, n).astype("float32"); a[a < -1000] = np.nan
        name = path.stem.upper()                         # e.g. N27E068
        lat0 = int(name[1:3]) * (1 if name[0] == "N" else -1); lon0 = int(name[4:7]) * (1 if name[3] == "E" else -1)
        return a, lat0 + 1, lon0, 1.0 / (n - 1), 1.0 / (n - 1)
    if ext == ".asc":
        head = {}
        with open(path) as f:
            for _ in range(6):
                k, v = f.readline().split(); head[k.lower()] = float(v)
        a = np.loadtxt(path, skiprows=6, dtype="float32"); a[a == head.get("nodata_value", -9999)] = np.nan
        cs = head["cellsize"]; return a, head["yllcorner"] + cs * a.shape[0], head["xllcorner"], cs, cs
    if ext in (".tif", ".tiff"):
        import rasterio
        with rasterio.open(path) as s:
            a = s.read(1).astype("float32"); t = s.transform
            return a, t.f, t.c, -t.e, t.a
    raise SystemExit(f"Unsupported file type {ext}")


def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    p = Path(sys.argv[1])
    if p.suffix.lower() == ".npy":
        dem = np.load(p).astype("float32")
        assert dem.shape == (N, N), f"expected {N}x{N}, got {dem.shape}"
    else:
        a, lat_top, lon_left, dlat, dlon = load(p)
        if not (lat_top - a.shape[0] * dlat <= B["south"] and lat_top >= B["north"] and lon_left <= B["west"] and lon_left + a.shape[1] * dlon >= B["east"]):
            raise SystemExit(f"File does not cover the pilot area {B}.")
        a = np.where(np.isnan(a), np.nanmedian(a), a)
        dem = bilinear(a, lat_top, lon_left, dlat, dlon)
    out = Path(__file__).resolve().parents[1] / "data" / "dem"; out.mkdir(parents=True, exist_ok=True)
    np.save(out / "pilot_dem.npy", dem)
    river = dem <= dem.min() + 0.6
    (out / "pilot_dem.json").write_text(json.dumps({"river_bed_m": round(float(np.median(dem[river])), 2), "source": p.name}))
    print(f"Saved {out/'pilot_dem.npy'}  min {dem.min():.1f} m  max {dem.max():.1f} m  river bed ~{np.median(dem[river]):.1f} m. Restart the backend.")


if __name__ == "__main__":
    main()
