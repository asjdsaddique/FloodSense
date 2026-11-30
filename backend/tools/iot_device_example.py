"""Example sensor: sends a reading to FloodSense every minute. Runs on a Raspberry Pi, a PC, or anything with Python.
Usage:  python iot_device_example.py --url http://localhost:8000 --key fsk_xxxxx
Replace read_sensor() with your real sensor code (ultrasonic level, rain tipping bucket, soil probe...)."""
import argparse, json, random, time, urllib.request


def read_sensor() -> float:
    return round(5.0 + random.random(), 2)       # demo value


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://localhost:8000")
    p.add_argument("--key", required=True, help="device key shown once in Admin > Sensors")
    p.add_argument("--every", type=int, default=60, help="seconds between readings")
    a = p.parse_args()
    while True:
        req = urllib.request.Request(a.url.rstrip("/") + "/api/iot/ingest", data=json.dumps({"value": read_sensor()}).encode(),
                                     headers={"Content-Type": "application/json", "X-Device-Key": a.key})
        try:
            print(urllib.request.urlopen(req, timeout=15).read().decode())
        except Exception as e:                    # no signal: keep going, send the next one
            print("send failed:", e)
        time.sleep(a.every)


if __name__ == "__main__":
    main()
