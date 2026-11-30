"""Offline place list for Pakistan (name, province, lat, lon). Used by the place search so it still works without internet
and so common names resolve instantly. Coordinates are city centres rounded to 2 decimals."""
from typing import Dict, List

PLACES = [
    ("Karachi", "Sindh", 24.86, 67.01), ("Hyderabad", "Sindh", 25.39, 68.37), ("Sukkur", "Sindh", 27.71, 68.86), ("Larkana", "Sindh", 27.56, 68.21),
    ("Nawabshah", "Sindh", 26.25, 68.41), ("Mirpur Khas", "Sindh", 25.53, 69.01), ("Jacobabad", "Sindh", 28.28, 68.45), ("Shikarpur", "Sindh", 27.96, 68.64),
    ("Khairpur", "Sindh", 27.53, 68.76), ("Dadu", "Sindh", 26.73, 67.78), ("Thatta", "Sindh", 24.75, 67.92), ("Badin", "Sindh", 24.66, 68.84),
    ("Sanghar", "Sindh", 26.05, 68.95), ("Ghotki", "Sindh", 28.00, 69.32), ("Kashmore", "Sindh", 28.43, 69.58), ("Jamshoro", "Sindh", 25.43, 68.28),
    ("Kotri", "Sindh", 25.37, 68.31), ("Tando Allahyar", "Sindh", 25.46, 68.72), ("Moro", "Sindh", 26.66, 68.00), ("Rohri", "Sindh", 27.69, 68.90),
    ("Lahore", "Punjab", 31.52, 74.36), ("Faisalabad", "Punjab", 31.42, 73.08), ("Rawalpindi", "Punjab", 33.60, 73.04), ("Gujranwala", "Punjab", 32.16, 74.19),
    ("Multan", "Punjab", 30.16, 71.52), ("Bahawalpur", "Punjab", 29.40, 71.68), ("Sargodha", "Punjab", 32.08, 72.67), ("Sialkot", "Punjab", 32.49, 74.53),
    ("Sheikhupura", "Punjab", 31.71, 73.98), ("Rahim Yar Khan", "Punjab", 28.42, 70.30), ("Jhang", "Punjab", 31.27, 72.32), ("Dera Ghazi Khan", "Punjab", 30.05, 70.64),
    ("Gujrat", "Punjab", 32.57, 74.08), ("Sahiwal", "Punjab", 30.66, 73.11), ("Kasur", "Punjab", 31.12, 74.45), ("Okara", "Punjab", 30.81, 73.45),
    ("Chiniot", "Punjab", 31.72, 72.98), ("Hafizabad", "Punjab", 32.07, 73.69), ("Sadiqabad", "Punjab", 28.31, 70.13), ("Burewala", "Punjab", 30.17, 72.65),
    ("Khanewal", "Punjab", 30.30, 71.93), ("Muzaffargarh", "Punjab", 30.07, 71.19), ("Mandi Bahauddin", "Punjab", 32.59, 73.49), ("Jhelum", "Punjab", 32.93, 73.73),
    ("Pakpattan", "Punjab", 30.34, 73.39), ("Layyah", "Punjab", 30.96, 70.94), ("Vehari", "Punjab", 30.04, 72.35), ("Bhakkar", "Punjab", 31.63, 71.06),
    ("Mianwali", "Punjab", 32.58, 71.54), ("Attock", "Punjab", 33.77, 72.36), ("Chakwal", "Punjab", 32.93, 72.86), ("Rajanpur", "Punjab", 29.10, 70.33),
    ("Taunsa", "Punjab", 30.70, 70.65), ("Kot Addu", "Punjab", 30.47, 70.97), ("Alipur", "Punjab", 29.38, 70.91), ("Jampur", "Punjab", 29.64, 70.59),
    ("Islamabad", "Islamabad Capital Territory", 33.68, 73.05), ("Peshawar", "Khyber Pakhtunkhwa", 34.01, 71.58), ("Mardan", "Khyber Pakhtunkhwa", 34.20, 72.04),
    ("Mingora (Swat)", "Khyber Pakhtunkhwa", 34.77, 72.36), ("Nowshera", "Khyber Pakhtunkhwa", 34.02, 71.97), ("Charsadda", "Khyber Pakhtunkhwa", 34.15, 71.74),
    ("Abbottabad", "Khyber Pakhtunkhwa", 34.15, 73.21), ("Kohat", "Khyber Pakhtunkhwa", 33.59, 71.44), ("Dera Ismail Khan", "Khyber Pakhtunkhwa", 31.83, 70.90),
    ("Bannu", "Khyber Pakhtunkhwa", 32.99, 70.60), ("Swabi", "Khyber Pakhtunkhwa", 34.12, 72.47), ("Mansehra", "Khyber Pakhtunkhwa", 34.33, 73.20),
    ("Chitral", "Khyber Pakhtunkhwa", 35.85, 71.79), ("Timergara (Dir)", "Khyber Pakhtunkhwa", 34.83, 71.84), ("Lakki Marwat", "Khyber Pakhtunkhwa", 32.61, 70.91),
    ("Hangu", "Khyber Pakhtunkhwa", 33.53, 71.06), ("Battagram", "Khyber Pakhtunkhwa", 34.68, 73.02),
    ("Quetta", "Balochistan", 30.18, 66.98), ("Gwadar", "Balochistan", 25.12, 62.33), ("Turbat", "Balochistan", 26.00, 63.05), ("Khuzdar", "Balochistan", 27.81, 66.61),
    ("Sibi", "Balochistan", 29.54, 67.88), ("Zhob", "Balochistan", 31.34, 69.45), ("Loralai", "Balochistan", 30.37, 68.60), ("Hub", "Balochistan", 25.04, 66.88),
    ("Dera Murad Jamali", "Balochistan", 28.55, 68.22), ("Usta Muhammad", "Balochistan", 28.18, 68.04), ("Chaman", "Balochistan", 30.92, 66.45),
    ("Gilgit", "Gilgit-Baltistan", 35.92, 74.31), ("Skardu", "Gilgit-Baltistan", 35.30, 75.63), ("Hunza (Karimabad)", "Gilgit-Baltistan", 36.32, 74.66),
    ("Muzaffarabad", "Azad Kashmir", 34.37, 73.47), ("Mirpur", "Azad Kashmir", 33.15, 73.75), ("Kotli", "Azad Kashmir", 33.52, 73.90), ("Rawalakot", "Azad Kashmir", 33.86, 73.76),
]


def search(q: str, limit: int = 8) -> List[Dict]:
    q = q.strip().lower()
    if len(q) < 2:
        return []
    scored = []
    for name, prov, lat, lon in PLACES:
        n = name.lower()
        if n.startswith(q):
            k = 0
        elif any(w.startswith(q) for w in n.replace("(", " ").replace(")", " ").split()):
            k = 1
        elif q in n:
            k = 2
        else:
            continue
        scored.append((k, name, prov, lat, lon))
    scored.sort()
    return [{"name": n, "province": p, "lat": la, "lon": lo, "source": "built-in"} for _, n, p, la, lo in scored[:limit]]
