#include <Wire.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <Adafruit_HTU21DF.h>
#include <Adafruit_SGP40.h>
#include "esp_sleep.h"
#include "secrets.h"

const char* wifiNev    = WIFI_SSID;
const char* wifiJelszo = WIFI_PASS;

const uint8_t htuSdaPin = 8;
const uint8_t htuSclPin = 9;
const uint8_t sgpSdaPin = 10;
const uint8_t sgpSclPin = 11;

const uint32_t mintavetelIdokozMs       = 1000;
const uint32_t htuMindenNadikMinta      = 10;
const uint32_t elsoKuldesKesleltetesMp  = 60;
const uint32_t kuldesIdokozMp           = 3600;
const uint32_t ebrentartoIdokozMp       = 10;
const uint32_t ebrentartoImpulzusMs     = 300;
const uint32_t wifiIdotullepesMs        = 15000;

const bool allandoTerheles = true;

Adafruit_HTU21DF htuSzenzor;
Adafruit_SGP40   sgpSzenzor;
bool htuRendben = false;
bool sgpRendben = false;

float    homerseklet    = 25.0;
float    paratartalom   = 50.0;
int32_t  vocIndex       = 0;
uint32_t mintaSzamlalo  = 0;

uint32_t kovetkezoUtemMs;
uint32_t kovetkezoKuldesMs;
uint32_t utolsoEbrentartasMs;

void htuOlvasas() {
  if (!htuRendben) return;
  float mertHomerseklet  = htuSzenzor.readTemperature();
  float mertParatartalom = htuSzenzor.readHumidity();
  if (!isnan(mertHomerseklet) && !isnan(mertParatartalom)) {
    homerseklet  = mertHomerseklet;
    paratartalom = mertParatartalom;
  }
}

void egyMintavetel() {
  if (mintaSzamlalo % htuMindenNadikMinta == 0) htuOlvasas();
  if (sgpRendben) vocIndex = sgpSzenzor.measureVocIndex(homerseklet, paratartalom);
  mintaSzamlalo++;
}

void varakozasKovetkezoUtemig(bool aludhat) {
  kovetkezoUtemMs += mintavetelIdokozMs;
  int32_t hatralevoIdo = (int32_t)(kovetkezoUtemMs - millis());
  if (hatralevoIdo <= 0) {
    kovetkezoUtemMs = millis();
    return;
  }
  if (aludhat && hatralevoIdo > 20) {
    Serial.flush();
    esp_sleep_enable_timer_wakeup((uint64_t)hatralevoIdo * 1000ULL);
    esp_light_sleep_start();
  } else {
    delay(hatralevoIdo);
  }
}

void ebrentartoImpulzus() {
  WiFi.mode(WIFI_STA);
  delay(ebrentartoImpulzusMs);
  WiFi.mode(WIFI_OFF);
}

bool kuldesAdafruitra(const char* csatornaKulcs, float ertek) {
  HTTPClient httpKliens;
  String urlCim = String("https://io.adafruit.com/api/v2/") + AIO_USERNAME + "/feeds/" + csatornaKulcs + "/data";
  httpKliens.begin(urlCim);
  httpKliens.addHeader("Content-Type", "application/json");
  httpKliens.addHeader("X-AIO-Key", AIO_KEY);
  int valaszKod = httpKliens.POST("{\"value\": " + String(ertek, 2) + "}");
  httpKliens.end();

  bool sikeres = (valaszKod == 200 || valaszKod == 201);
  Serial.printf("[Adafruit IO] %s = %.2f -> %s (%d)\n", csatornaKulcs, ertek, sikeres ? "OK" : "HIBA", valaszKod);
  return sikeres;
}

void csatlakozasEsKuldes() {
  Serial.printf("KÜLDÉS -> %.2f °C | %.2f %% | VOC: %ld\n", homerseklet, paratartalom, (long)vocIndex);

  if (WiFi.status() != WL_CONNECTED) {
    WiFi.mode(WIFI_STA);
    if (allandoTerheles) WiFi.setSleep(false);
    WiFi.begin(wifiNev, wifiJelszo);
  }

  uint32_t kezdesIdo = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - kezdesIdo < wifiIdotullepesMs) {
    egyMintavetel();
    varakozasKovetkezoUtemig(false);
  }

  if (WiFi.status() == WL_CONNECTED) {
    if (htuRendben) {
      kuldesAdafruitra("homerseklet", homerseklet);
      kuldesAdafruitra("paratartalom", paratartalom);
    }
    if (sgpRendben) kuldesAdafruitra("voc", vocIndex);
  } else {
    Serial.println("HIBA: Wi-Fi csatlakozás sikertelen.");
  }

  if (!allandoTerheles) {
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
  }
  utolsoEbrentartasMs = millis();
}

void setup() {
  Serial.begin(115200);
  delay(500);
  Serial.println("\n--- ESP32-S3 INDUL ---");

  WiFi.persistent(false);
  if (allandoTerheles) {
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false);
    WiFi.begin(wifiNev, wifiJelszo);
  } else {
    WiFi.mode(WIFI_OFF);
  }

  Wire.begin(htuSdaPin, htuSclPin);
  Wire1.begin(sgpSdaPin, sgpSclPin);

  htuRendben = htuSzenzor.begin(&Wire);
  Serial.println(htuRendben ? "OK: HTU21D kész." : "HIBA: HTU21D nem található (SDA=8, SCL=9)!");
  sgpRendben = sgpSzenzor.begin(&Wire1);
  Serial.println(sgpRendben ? "OK: SGP40 kész." : "HIBA: SGP40 nem található (SDA=10, SCL=11)!");

  htuOlvasas();

  uint32_t jelenlegiIdo = millis();
  kovetkezoUtemMs     = jelenlegiIdo;
  kovetkezoKuldesMs   = jelenlegiIdo + elsoKuldesKesleltetesMp * 1000UL;
  utolsoEbrentartasMs = jelenlegiIdo;
}

void loop() {
  egyMintavetel();

  uint32_t jelenlegiIdo = millis();
  if ((int32_t)(jelenlegiIdo - kovetkezoKuldesMs) >= 0) {
    csatlakozasEsKuldes();
    kovetkezoKuldesMs += kuldesIdokozMp * 1000UL;
  } else if (!allandoTerheles && jelenlegiIdo - utolsoEbrentartasMs >= ebrentartoIdokozMp * 1000UL) {
    ebrentartoImpulzus();
    utolsoEbrentartasMs = jelenlegiIdo;
  }

  varakozasKovetkezoUtemig(!allandoTerheles);
}