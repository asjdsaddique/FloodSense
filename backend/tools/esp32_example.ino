// ESP32 river-level sensor -> FloodSense. Fill in WiFi, URL and the device key from Admin > Sensors.
#include <WiFi.h>
#include <HTTPClient.h>
const char* SSID = "your-wifi"; const char* PASS = "your-pass";
const char* URL = "https://your-api.example.com/api/iot/ingest";
const char* KEY = "fsk_xxxxxxxx";
float readLevelMetres() { return 5.0 + (analogRead(34) / 4095.0); }   // replace with your sensor
void setup() { Serial.begin(115200); WiFi.begin(SSID, PASS); while (WiFi.status() != WL_CONNECTED) delay(500); }
void loop() {
  HTTPClient http; http.begin(URL);
  http.addHeader("Content-Type", "application/json"); http.addHeader("X-Device-Key", KEY);
  int code = http.POST("{\"value\": " + String(readLevelMetres(), 2) + "}");
  Serial.println(code); http.end();
  delay(60000);
}
