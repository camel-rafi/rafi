// RaFi · Raspberry Pi RF 수집기용 ESP32-C6 센서 펌웨어 v3 (2026-11-29)
// 보드: ESP32-C6 Super Mini / Arduino esp32 3.3.x
//   도구 메뉴: USB CDC On Boot = Enabled (USB-C 포트가 곧 시리얼. 속도 값과 관계없이 USB 속도로 나간다)
//
// 실험용 rafi_pkt_log(v1-led)와 같은 줄을 내보낸다. 바뀐 점:
//   - LED 제거 (켜질 때 끈다). 판정 결과는 서버 대시보드에서 본다
//   - 켜질 때 "# RAFI_RF_SENSOR v2", 이어서 "# ID <ESP MAC> fw=v2 ch=<채널>"
//   - 입력 "i": ID 줄을 다시 보낸다 (Pi 수집기가 연결할 때 묻는다)
// v3 (2026-11-29):
//   - 국가 코드를 KR로 둔다. ESP-IDF 기본값 "01"(world safe)은 1~11번만 허용해서 c12·c13이 듣지 못했다
//   - 채널 변경이 실패하면 "# CH"를 보내지 않고 "# ERR c<번호> <이유>"를 보낸다 (전에는 실패해도 CH를 보냈다)
//   - ID 줄에 cc=<국가 코드>를 붙인다
// ESP는 판단하지 않는다. 특징 계산은 Pi(python -m rafi.rf.collector), 점수는 서버가 한다.
//
// MAC은 그대로 내보낸다. Pi가 받자마자 별칭으로 바꾸므로 진짜 MAC은 Pi 밖으로 나가지 않는다.
// 이 보드를 PC에 직접 꽂아 기록하면 진짜 MAC이 그대로 남으니, 그 기록은 Git에 올리지 않는다.
//
// 출력 줄 (모두 쉼표 구분, t = rx_ctrl.timestamp µs, 32비트라 약 71분마다 0으로 돌아감)
//   B,t,ch,ra,ta,tid,ssn,bitmap16,rssi    Compressed BlockAck (ra = 데이터를 보낸 쪽, ta = BlockAck를 보낸 쪽)
//   X,t,ch,ra,ta,bactrl,len,rssi           그 밖의 BlockAck (Wi-Fi 6 Multi-STA 등) — 개수 확인용
//   D,t,ch,ta,ra,fc0,fc1,seq,len,rssi      해독된 데이터 프레임 (len = FCS 제외 길이)
//   A,t,ch,ra,rssi                         ACK
//   K,t,ch,bssid,rssi,ssid                 비콘 (같은 AP는 5초에 한 번만)
//   S,t,ms,ev,drop,misc,err,mgmt,ctrl,data 1초 요약 (drop = 기록 버퍼가 넘쳐 버린 이벤트 수)
//   # RAFI_RF_SENSOR v3 / # ID mac fw=v3 ch=n cc=KR / # CH n / # ERR 내용 / # MARK t 라벨
//
// 시리얼 입력: "c6" = 채널 6 고정(1~13), "i" = ID 다시 보내기, "m 라벨" = 구분 표시(실험용)

#include <WiFi.h>
#include "esp_wifi.h"
#include "esp_mac.h"

#define FW_VERSION "v3"
#define COUNTRY "KR"                 // 한국: 1~13번
uint8_t channel = 6;                 // 시작 채널. Pi 수집기가 연결할 때 c<번호>로 바꾼다
const bool SHOW_FULL_MAC = true;     // Pi가 등록 기기와 맞추고 별칭으로 바꾸므로 true. false면 FNV 해시
const uint8_t LED_PIN = 8;           // 내장 RGB LED (WS2812, GPIO8). v2는 끄기만 한다

// ===== 이벤트 버퍼 =====
struct Ev {
  uint32_t t;
  char     type;                     // 'B','X','D','A'
  uint8_t  ch;
  int8_t   rssi;
  uint8_t  a[6], b[6];
  uint16_t x, y;                     // B: tid, ssn / X: bactrl, len / D: fc(=fc0|fc1<<8), seq
  uint16_t len;                      // D: 길이
  uint8_t  bm[8];                    // B: 체크표
};
const int RING = 1536;
Ev ring[RING];
int head = 0, tail = 0;

struct Bcn { uint32_t t; uint8_t ch; int8_t rssi; uint8_t bssid[6]; char ssid[33]; };
const int BRING = 16;
Bcn bring[BRING];
int bhead = 0, btail = 0;

const int MAXAP = 48;                // 비콘 출력 간격 제한용
uint8_t apMac[MAXAP][6];
uint32_t apLast[MAXAP];
int nAp = 0;

struct Count { uint32_t ev, drop, misc, err, mgmt, ctrl, data; };
Count cnt;

portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;

static Ev* newEv() {                 // mux 안에서만 호출
  int next = (head + 1) % RING;
  if (next == tail) { cnt.drop++; return nullptr; }
  Ev* e = &ring[head];
  head = next;
  cnt.ev++;
  return e;
}

static bool beaconDue(const uint8_t* bssid, uint32_t nowMs) {   // mux 안에서만 호출
  for (int i = 0; i < nAp; i++) {
    if (memcmp(apMac[i], bssid, 6) == 0) {
      if (nowMs - apLast[i] < 5000) return false;
      apLast[i] = nowMs;
      return true;
    }
  }
  if (nAp < MAXAP) { memcpy(apMac[nAp], bssid, 6); apLast[nAp] = nowMs; nAp++; }
  return true;
}

void onPacket(void* buf, wifi_promiscuous_pkt_type_t type) {
  const wifi_promiscuous_pkt_t* p = (const wifi_promiscuous_pkt_t*)buf;
  const wifi_pkt_rx_ctrl_t& c = p->rx_ctrl;
  uint32_t nowMs = millis();

  portENTER_CRITICAL(&mux);
  if (type == WIFI_PKT_MISC) { cnt.misc++; portEXIT_CRITICAL(&mux); return; }
  if (c.rx_state != 0)       { cnt.err++;  portEXIT_CRITICAL(&mux); return; }
  if (c.sig_len < 10)        { portEXIT_CRITICAL(&mux); return; }

  const uint8_t* f = p->payload;
  uint8_t fc0 = f[0], fc1 = f[1];
  uint8_t ftype = (fc0 >> 2) & 0x3;          // 0: 관리, 1: 제어, 2: 데이터
  uint16_t len = c.sig_len - 4;              // FCS 제외

  if (ftype == 0) {
    cnt.mgmt++;
    if (fc0 == 0x80 && c.sig_len >= 40 && beaconDue(f + 16, nowMs)) {   // 비콘
      int nb = (bhead + 1) % BRING;
      if (nb != btail) {
        Bcn& b = bring[bhead];
        b.t = c.timestamp; b.ch = c.channel; b.rssi = c.rssi;
        memcpy(b.bssid, f + 16, 6);
        b.ssid[0] = 0;
        // 24 B 헤더 + 12 B 고정 필드 뒤 첫 태그가 SSID (태그 번호 0)
        if (f[36] == 0) {
          int sl = f[37];
          if (sl > 32) sl = 32;
          if (38 + sl <= len) {
            for (int i = 0; i < sl; i++) {
              char ch = (char)f[38 + i];
              b.ssid[i] = (ch == ',' || ch < 32 || ch > 126) ? '_' : ch;
            }
            b.ssid[sl] = 0;
          }
        }
        bhead = nb;
      }
    }
  } else if (ftype == 1) {
    cnt.ctrl++;
    if (fc0 == 0x94 && c.sig_len >= 24) {                 // BlockAck
      uint16_t baCtrl = f[16] | (f[17] << 8);
      bool compressed = (baCtrl & 0x0004) && !(baCtrl & 0x0002) && c.sig_len >= 32;
      Ev* e = newEv();
      if (e) {
        e->t = c.timestamp; e->ch = c.channel; e->rssi = c.rssi;
        memcpy(e->a, f + 4, 6);                           // RA = 데이터를 보낸 쪽
        memcpy(e->b, f + 10, 6);                          // TA = BlockAck를 보낸 쪽
        if (compressed) {
          e->type = 'B';
          e->x = (baCtrl >> 12) & 0xF;                    // TID
          e->y = ((f[18] | (f[19] << 8)) >> 4) & 0x0FFF;  // 시작 순번
          memcpy(e->bm, f + 20, 8);
        } else {
          e->type = 'X';
          e->x = baCtrl;
          e->y = len;
        }
      }
    } else if (fc0 == 0xD4) {                             // ACK
      Ev* e = newEv();
      if (e) {
        e->type = 'A'; e->t = c.timestamp; e->ch = c.channel; e->rssi = c.rssi;
        memcpy(e->a, f + 4, 6);
      }
    }
  } else if (ftype == 2 && c.sig_len >= 24) {
    cnt.data++;
    Ev* e = newEv();
    if (e) {
      e->type = 'D'; e->t = c.timestamp; e->ch = c.channel; e->rssi = c.rssi;
      memcpy(e->a, f + 10, 6);                            // TA = 보낸 쪽
      memcpy(e->b, f + 4, 6);                             // RA = 받는 쪽
      e->x = fc0 | (fc1 << 8);
      e->y = (f[22] | (f[23] << 8)) >> 4;                 // 순번
      e->len = len;
    }
  }
  portEXIT_CRITICAL(&mux);
}

static void printMac(const uint8_t* m) {
  if (SHOW_FULL_MAC) {
    Serial.printf("%02x:%02x:%02x:%02x:%02x:%02x", m[0], m[1], m[2], m[3], m[4], m[5]);
  } else {
    uint32_t h = 2166136261u;
    for (int i = 0; i < 6; i++) { h ^= m[i]; h *= 16777619u; }
    Serial.printf("h%08lx", (unsigned long)h);
  }
}

static void printEv(const Ev& e) {
  Serial.printf("%c,%lu,%u,", e.type, (unsigned long)e.t, e.ch);
  if (e.type == 'B') {
    printMac(e.a); Serial.print(','); printMac(e.b);
    Serial.printf(",%u,%u,%02x%02x%02x%02x%02x%02x%02x%02x,%d\n", e.x, e.y,
                  e.bm[0], e.bm[1], e.bm[2], e.bm[3], e.bm[4], e.bm[5], e.bm[6], e.bm[7], e.rssi);
  } else if (e.type == 'X') {
    printMac(e.a); Serial.print(','); printMac(e.b);
    Serial.printf(",%04x,%u,%d\n", e.x, e.y, e.rssi);
  } else if (e.type == 'D') {
    printMac(e.a); Serial.print(','); printMac(e.b);
    Serial.printf(",%02x,%02x,%u,%u,%d\n", e.x & 0xFF, e.x >> 8, e.y, e.len, e.rssi);
  } else if (e.type == 'A') {
    printMac(e.a);
    Serial.printf(",%d\n", e.rssi);
  }
}

static void printId() {
  uint8_t mac[6];
  esp_read_mac(mac, ESP_MAC_WIFI_STA);
  char cc[3] = {0};
  esp_wifi_get_country_code(cc);
  Serial.printf("# ID %02x:%02x:%02x:%02x:%02x:%02x fw=%s ch=%u cc=%s\n",
                mac[0], mac[1], mac[2], mac[3], mac[4], mac[5], FW_VERSION, channel, cc);
}

static void handleSerialInput() {
  if (!Serial.available()) return;
  String s = Serial.readStringUntil('\n');
  s.trim();
  if (s.length() == 0) return;
  if (s[0] == 'm' || s[0] == 'M') {
    String label = s.substring(1);
    label.trim();
    label.replace(",", "_");
    // esp_timer 시각. rx_ctrl.timestamp와 같은 시계인지는 보장되지 않는다 (실험 기록용)
    uint32_t t = (uint32_t)esp_timer_get_time();
    Serial.printf("# MARK %lu %s\n", (unsigned long)t, label.c_str());
  } else if (s[0] == 'c' || s[0] == 'C') {
    int ch = s.substring(1).toInt();
    if (ch >= 1 && ch <= 13) {
      esp_err_t err = esp_wifi_set_channel((uint8_t)ch, WIFI_SECOND_CHAN_NONE);
      if (err == ESP_OK) {
        channel = ch;
        Serial.printf("# CH %u\n", channel);
      } else {                                  // 채널은 그대로다. Pi가 상태 보고에 띄운다
        Serial.printf("# ERR c%d %s\n", ch, esp_err_to_name(err));
      }
    } else {
      Serial.printf("# ERR c%d out_of_range\n", ch);
    }
  } else if (s[0] == 'i' || s[0] == 'I') {
    printId();
  }
}

void setup() {
  Serial.begin(115200);
  delay(1500);
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();
  esp_err_t cerr = esp_wifi_set_country_code(COUNTRY, false);   // false: 공유기 국가 정보(802.11d)를 따르지 않는다
  if (cerr != ESP_OK) Serial.printf("# ERR country %s\n", esp_err_to_name(cerr));
  esp_wifi_set_ps(WIFI_PS_NONE);              // 수신 시각 정확도

  wifi_promiscuous_filter_t f = { .filter_mask =
      WIFI_PROMIS_FILTER_MASK_MGMT | WIFI_PROMIS_FILTER_MASK_CTRL |
      WIFI_PROMIS_FILTER_MASK_DATA | WIFI_PROMIS_FILTER_MASK_MISC };
  wifi_promiscuous_filter_t cf = { .filter_mask = WIFI_PROMIS_CTRL_FILTER_MASK_ALL };
  esp_wifi_set_promiscuous_filter(&f);
  esp_wifi_set_promiscuous_ctrl_filter(&cf);
  esp_wifi_set_promiscuous_rx_cb(onPacket);
  esp_wifi_set_promiscuous(true);
  esp_wifi_set_channel(channel, WIFI_SECOND_CHAN_NONE);

  rgbLedWrite(LED_PIN, 0, 0, 0);              // LED는 쓰지 않는다 (Arduino esp32 3.x)
  Serial.println("# RAFI_RF_SENSOR " FW_VERSION);
  printId();
  Serial.printf("# CH %u\n", channel);
}

void loop() {
  static uint32_t lastSec = millis();
  handleSerialInput();

  // 이벤트 출력 (한 번에 최대 128개씩 꺼내서 콜백을 오래 막지 않음)
  static Ev local[128];
  int n = 0;
  portENTER_CRITICAL(&mux);
  while (tail != head && n < 128) { local[n++] = ring[tail]; tail = (tail + 1) % RING; }
  portEXIT_CRITICAL(&mux);
  for (int i = 0; i < n; i++) printEv(local[i]);

  Bcn bl[4];
  int nb = 0;
  portENTER_CRITICAL(&mux);
  while (btail != bhead && nb < 4) { bl[nb++] = bring[btail]; btail = (btail + 1) % BRING; }
  portEXIT_CRITICAL(&mux);
  for (int i = 0; i < nb; i++) {
    Serial.printf("K,%lu,%u,", (unsigned long)bl[i].t, bl[i].ch);
    printMac(bl[i].bssid);
    Serial.printf(",%d,%s\n", bl[i].rssi, bl[i].ssid);
  }

  if (millis() - lastSec >= 1000) {
    lastSec += 1000;
    Count s;
    portENTER_CRITICAL(&mux);
    s = cnt;
    memset(&cnt, 0, sizeof(cnt));
    portEXIT_CRITICAL(&mux);
    Serial.printf("S,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu,%lu\n",
                  (unsigned long)esp_timer_get_time(), (unsigned long)millis(),
                  (unsigned long)s.ev, (unsigned long)s.drop, (unsigned long)s.misc,
                  (unsigned long)s.err, (unsigned long)s.mgmt, (unsigned long)s.ctrl,
                  (unsigned long)s.data);
  }
  if (n == 0 && nb == 0) delay(2);
}
