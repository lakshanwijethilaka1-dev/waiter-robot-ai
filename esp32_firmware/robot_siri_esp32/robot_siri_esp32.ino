/*
 * ============================================================================
 * ROBOT SIRI AI — 24/7 NON-STOP WIFI ESP32 MOTOR & 3-ZONE ULTRASONIC FIRMWARE
 * Siridevi Hotel Autonomous Voice-Controlled Waiter Robot (Protocol v2)
 * ============================================================================
 *
 * SIGNAL FLOW (All on the SAME Wi-Fi Network):
 *   1) Phone/Tablet (https://<Pi-IP>:8443) -> Captures Voice (Mic) + Vision (Camera)
 *   2) Raspberry Pi Brain (waiter-robot.service) -> Understands Voice + ArUco Pose
 *   3) ESP32 Executor (this firmware) -> Executes EVERY motor command in <1ms over Wi-Fi!
 *
 * WIRING GUIDE (ESP32 DevKit V1 -> L298N / TB6612FNG + 3x HC-SR04):
 * 1) Motor Driver (L298N or TB6612FNG):
 *    - ENA / PWMA (Left Speed PWM)  -> ESP32 GPIO 14
 *    - IN1 / AIN1 (Left Forward)    -> ESP32 GPIO 27
 *    - IN2 / AIN2 (Left Backward)   -> ESP32 GPIO 26
 *    - IN3 / BIN1 (Right Forward)   -> ESP32 GPIO 25
 *    - IN4 / BIN2 (Right Backward)  -> ESP32 GPIO 33
 *    - ENB / PWMB (Right Speed PWM) -> ESP32 GPIO 32
 *    (If using TB6612FNG, tie STBY -> 3.3V)
 *
 * 2) 3x HC-SR04 Ultrasonic Obstacle Sensors (5V VCC; use 1k + 2k divider on ECHO):
 *    - LEFT   Sensor: TRIG -> GPIO 18 | ECHO -> GPIO 19
 *    - CENTER Sensor: TRIG -> GPIO 5  | ECHO -> GPIO 17
 *    - RIGHT  Sensor: TRIG -> GPIO 16 | ECHO -> GPIO 4
 *
 * 3) Status LED: Built-in GPIO 2 (blinks while searching Wi-Fi, solid ON when linked to Pi)
 * 4) Optional Tray Sensor: GPIO 23 | Optional 12V Battery Divider: GPIO 34
 */

#include <WiFi.h>
#include <WiFiUdp.h>
#include <WebServer.h>
#include <HTTPClient.h>
#include <ESPmDNS.h>

// ===================== CONFIGURE SAME WIFI AS RASPBERRY PI =====================
const char* WIFI_SSID     = "YOUR_HOTEL_WIFI_SSID";
const char* WIFI_PASSWORD = "YOUR_HOTEL_WIFI_PASSWORD";
String      piHostIp      = "10.101.40.210"; // Auto-updates automatically if Pi IP changes!
int         piHttpPort    = 8080;            // Waiter-Robot-AI HTTP port (5480 also supported)
const int   UDP_FAST_PORT = 4210;            // <1ms Zero-Handshake Motor Command Port
// ===============================================================================

const int PIN_LED = 2;
const int PIN_ENA = 14;
const int PIN_IN1 = 27;
const int PIN_IN2 = 26;
const int PIN_IN3 = 25;
const int PIN_IN4 = 33;
const int PIN_ENB = 32;

const int TRIG_L = 18, ECHO_L = 19;
const int TRIG_C = 5,  ECHO_C = 17;
const int TRIG_R = 16, ECHO_R = 4;

const int PIN_TRAY    = 23;
const int PIN_BAT_ADC = 34;
const bool ENABLE_TRAY_SENSOR = false;
const bool ENABLE_BAT_ADC     = false;

WebServer server(80);
WiFiUDP udp;
WiFiClient persistentPiClient;
HTTPClient persistentHttp;

String currentCmd = "stop";
int currentSpeed  = 0;
int leftPwmNow    = 0;
int rightPwmNow   = 0;
unsigned long lastMotorCmdMs   = 0;
const unsigned long MOTOR_DEADMAN_MS = 4000; // Auto-stop if Pi heartbeat stops >4s while moving
unsigned long lastSensorPostMs = 0;
unsigned long lastBatPostMs    = 0;
unsigned long lastWifiCheckMs  = 0;
bool trayHadPlate = false;
unsigned long plateLiftedAtMs  = 0;
char udpBuf[96];

int distLeftCm = 200, distCenterCm = 200, distRightCm = 200;

void driveWheelChannel(int pinIn1, int pinIn2, int pinEn, int signedPwm) {
  int mag = constrain(abs(signedPwm), 0, 255);
  if (mag < 15) {
    digitalWrite(pinIn1, LOW);
    digitalWrite(pinIn2, LOW);
    analogWrite(pinEn, 0);
  } else if (signedPwm > 0) {
    digitalWrite(pinIn1, HIGH);
    digitalWrite(pinIn2, LOW);
    analogWrite(pinEn, mag);
  } else {
    digitalWrite(pinIn1, LOW);
    digitalWrite(pinIn2, HIGH);
    analogWrite(pinEn, mag);
  }
}

void setDifferentialMotors(int lPwm, int rPwm, const String& label) {
  lastMotorCmdMs = millis();
  lPwm = constrain(lPwm, -255, 255);
  rPwm = constrain(rPwm, -255, 255);

  // Hardware safety reflex: refuse forward wheel motion if obstacle < 26cm directly ahead!
  if (lPwm > 0 && rPwm > 0 && distCenterCm < 26) {
    lPwm = 0;
    rPwm = 0;
    currentCmd = "stop";
  } else {
    currentCmd = label;
  }

  leftPwmNow = lPwm;
  rightPwmNow = rPwm;
  currentSpeed = max(abs(lPwm), abs(rPwm));
  driveWheelChannel(PIN_IN1, PIN_IN2, PIN_ENA, lPwm);
  driveWheelChannel(PIN_IN3, PIN_IN4, PIN_ENB, rPwm);
}

void brakeMotors() {
  lastMotorCmdMs = millis();
  currentCmd = "stop";
  currentSpeed = 0;
  leftPwmNow = 0;
  rightPwmNow = 0;
  digitalWrite(PIN_IN1, HIGH); digitalWrite(PIN_IN2, HIGH);
  digitalWrite(PIN_IN3, HIGH); digitalWrite(PIN_IN4, HIGH);
  analogWrite(PIN_ENA, 0);
  analogWrite(PIN_ENB, 0);
}

void setMotors(const String& cmd, int spd) {
  int pwm = constrain(spd, 90, 255);
  if (cmd == "forward") {
    setDifferentialMotors(pwm, pwm, "forward");
  } else if (cmd == "backward") {
    setDifferentialMotors(-pwm, -pwm, "backward");
  } else if (cmd == "left") {
    setDifferentialMotors(-pwm, pwm, "left");
  } else if (cmd == "right") {
    setDifferentialMotors(pwm, -pwm, "right");
  } else if (cmd == "brake") {
    brakeMotors();
  } else {
    setDifferentialMotors(0, 0, "stop");
  }
}

void executePacketString(String msg, IPAddress senderIp) {
  msg.trim();
  if (msg.length() == 0) return;

  // Auto-learn Raspberry Pi IP dynamically from any UDP packet on the same Wi-Fi!
  if (senderIp[0] != 0 && senderIp.toString() != "0.0.0.0") {
    piHostIp = senderIp.toString();
  }

  // Discovery beacon from Raspberry Pi: "siri_pi:<ip>:<port>"
  if (msg.startsWith("siri_pi:")) {
    int p1 = msg.indexOf(':');
    int p2 = msg.indexOf(':', p1 + 1);
    if (p1 > 0 && p2 > p1) {
      piHostIp = msg.substring(p1 + 1, p2);
      int portVal = msg.substring(p2 + 1).toInt();
      if (portVal > 0) piHttpPort = portVal;
    }
    return;
  }

  // Protocol v2 smooth differential Left/Right PWM: "diff:<left_pwm>:<right_pwm>"
  if (msg.startsWith("diff:")) {
    int p1 = msg.indexOf(':');
    int p2 = msg.indexOf(':', p1 + 1);
    if (p1 > 0 && p2 > p1) {
      int lPwm = msg.substring(p1 + 1, p2).toInt();
      int rPwm = msg.substring(p2 + 1).toInt();
      String lbl = (lPwm == 0 && rPwm == 0) ? "stop" :
                   (lPwm > 0 && rPwm > 0) ? "forward" :
                   (lPwm < 0 && rPwm < 0) ? "backward" :
                   (lPwm < rPwm) ? "left" : "right";
      setDifferentialMotors(lPwm, rPwm, lbl);
    }
    return;
  }

  // Standard command: "<cmd>:<speed>"
  int colon = msg.indexOf(':');
  String cmd = colon > 0 ? msg.substring(0, colon) : msg;
  int spd = colon > 0 ? msg.substring(colon + 1).toInt() : (currentSpeed > 0 ? currentSpeed : 180);
  setMotors(cmd, spd);
}

void pollUdpAndSerialFastLane() {
  int pktSize = udp.parsePacket();
  while (pktSize > 0) {
    int len = udp.read(udpBuf, sizeof(udpBuf) - 1);
    if (len > 0) {
      udpBuf[len] = '\0';
      executePacketString(String(udpBuf), udp.remoteIP());
    }
    pktSize = udp.parsePacket();
  }

  while (Serial.available() > 0) {
    String line = Serial.readStringUntil('\n');
    executePacketString(line, IPAddress(0, 0, 0, 0));
  }
}

int readUltrasonicCm(int trigPin, int echoPin) {
  digitalWrite(trigPin, LOW);
  delayMicroseconds(2);
  digitalWrite(trigPin, HIGH);
  delayMicroseconds(10);
  digitalWrite(trigPin, LOW);
  long dur = pulseIn(echoPin, HIGH, 12000);
  if (dur <= 0) return 220;
  int cm = (int)(dur * 0.0343 / 2.0);
  return constrain(cm, 4, 220);
}

float cmToClearance(int cm) {
  if (cm <= 25) return 0.05f;
  if (cm >= 140) return 1.0f;
  return (float)(cm - 25) / 115.0f;
}

void postJsonToPi(const String& path, const String& jsonBody) {
  if (WiFi.status() != WL_CONNECTED) return;
  persistentHttp.setReuse(true);
  persistentHttp.setTimeout(260);
  String url = String("http://") + piHostIp + ":" + String(piHttpPort) + path;
  if (persistentHttp.begin(persistentPiClient, url)) {
    persistentHttp.addHeader("Content-Type", "application/json");
    persistentHttp.addHeader("Connection", "keep-alive");
    int code = persistentHttp.POST(jsonBody);
    persistentHttp.end();
    if (code <= 0 && piHttpPort == 8080) {
      piHttpPort = 5480;
    } else if (code <= 0 && piHttpPort == 5480) {
      piHttpPort = 8080;
    }
  }
}

void setupHttpRoutes() {
  server.on("/api/v1/status", HTTP_GET, []() {
    if (server.client() && server.client().remoteIP()[0] != 0) {
      piHostIp = server.client().remoteIP().toString();
    }
    String json = "{\"ok\":true,\"proto\":2,\"cmd\":\"" + currentCmd +
                  "\",\"speed\":" + String(currentSpeed) +
                  ",\"left_pwm\":" + String(leftPwmNow) +
                  ",\"right_pwm\":" + String(rightPwmNow) +
                  ",\"left_cm\":" + String(distLeftCm) +
                  ",\"center_cm\":" + String(distCenterCm) +
                  ",\"right_cm\":" + String(distRightCm) +
                  ",\"udp_port\":" + String(UDP_FAST_PORT) + "}";
    server.send(200, "application/json", json);
  });

  server.on("/cmd/diff", HTTP_ANY, []() {
    int l = server.hasArg("left") ? server.arg("left").toInt() : 0;
    int r = server.hasArg("right") ? server.arg("right").toInt() : 0;
    String lbl = (l == 0 && r == 0) ? "stop" : "diff";
    setDifferentialMotors(l, r, lbl);
    server.send(200, "application/json", "{\"ok\":true,\"proto\":2}");
  });

  const char* dirs[] = {"forward", "backward", "left", "right", "stop", "brake"};
  for (int i = 0; i < 6; i++) {
    String d = dirs[i];
    server.on(String("/cmd/") + d, HTTP_ANY, [d]() {
      int spd = server.hasArg("speed") ? server.arg("speed").toInt() : 185;
      setMotors(d, spd);
      server.send(200, "application/json", "{\"ok\":true,\"cmd\":\"" + currentCmd + "\"}");
    });
  }

  server.on("/api/v1/move", HTTP_POST, []() {
    String body = server.arg("plain");
    String cmd = "stop";
    if (body.indexOf("forward") >= 0) cmd = "forward";
    else if (body.indexOf("backward") >= 0) cmd = "backward";
    else if (body.indexOf("left") >= 0) cmd = "left";
    else if (body.indexOf("right") >= 0) cmd = "right";
    setMotors(cmd, 185);
    server.send(200, "application/json", "{\"ok\":true,\"cmd\":\"" + currentCmd + "\"}");
  });

  server.begin();
}

void setup() {
  Serial.begin(115200);
  pinMode(PIN_LED, OUTPUT);
  digitalWrite(PIN_LED, LOW);

  pinMode(PIN_ENA, OUTPUT); pinMode(PIN_ENB, OUTPUT);
  pinMode(PIN_IN1, OUTPUT); pinMode(PIN_IN2, OUTPUT);
  pinMode(PIN_IN3, OUTPUT); pinMode(PIN_IN4, OUTPUT);
  setDifferentialMotors(0, 0, "stop");

  pinMode(TRIG_L, OUTPUT); pinMode(ECHO_L, INPUT);
  pinMode(TRIG_C, OUTPUT); pinMode(ECHO_C, INPUT);
  pinMode(TRIG_R, OUTPUT); pinMode(ECHO_R, INPUT);
  if (ENABLE_TRAY_SENSOR) pinMode(PIN_TRAY, INPUT_PULLUP);

  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false); // Disable modem sleep -> <1ms UDP motor latency!
  WiFi.setAutoReconnect(true);
  WiFi.persistent(false);
  WiFi.setHostname("robot-siri-esp32");
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);

  Serial.print("[Robot Siri ESP32] Connecting to Wi-Fi");
  int tries = 0;
  while (WiFi.status() != WL_CONNECTED && tries++ < 35) {
    digitalWrite(PIN_LED, !digitalRead(PIN_LED));
    delay(300);
    Serial.print(".");
  }
  Serial.println();
  if (WiFi.status() == WL_CONNECTED) {
    digitalWrite(PIN_LED, HIGH);
    Serial.print("[Robot Siri ESP32] Connected! IP: ");
    Serial.println(WiFi.localIP());
    MDNS.begin("robot-siri-esp32");
  }

  udp.begin(UDP_FAST_PORT);
  setupHttpRoutes();
}

void loop() {
  // 1) Check <1ms UDP Wi-Fi & Serial motor commands on every CPU cycle
  pollUdpAndSerialFastLane();
  server.handleClient();

  unsigned long now = millis();

  // Safety deadman: stop motors if Raspberry Pi stops sending motion heartbeats or Wi-Fi drops
  if (currentCmd != "stop" && ((now - lastMotorCmdMs > MOTOR_DEADMAN_MS) || WiFi.status() != WL_CONNECTED)) {
    setDifferentialMotors(0, 0, "stop");
  }

  // 2) 24/7 Ultra-Fast 1-Second Phone Hotspot Wi-Fi Self-Healing Auto-Reconnect
  if (now - lastWifiCheckMs >= 1000) {
    lastWifiCheckMs = now;
    if (WiFi.status() != WL_CONNECTED) {
      digitalWrite(PIN_LED, !digitalRead(PIN_LED));
      WiFi.setSleep(false);
      WiFi.reconnect();
    } else {
      digitalWrite(PIN_LED, HIGH);
      // Auto-resolve waiter-robot.local via mDNS if Phone Hotspot assigned a new subnet IP!
      if (WiFi.localIP()[0] != 0 && !piHostIp.startsWith(String(WiFi.localIP()[0]) + "." + String(WiFi.localIP()[1]) + "." + String(WiFi.localIP()[2]) + ".")) {
        IPAddress mdnsPi = MDNS.queryHost("waiter-robot", 450);
        if (mdnsPi != INADDR_NONE && mdnsPi[0] != 0) {
          piHostIp = mdnsPi.toString();
        }
      }
    }
  }

  // 3) 3-Zone Ultrasonic Safety + Keep-Alive Telemetry to Raspberry Pi Brain
  if (now - lastSensorPostMs >= 260) {
    lastSensorPostMs = now;
    distLeftCm   = readUltrasonicCm(TRIG_L, ECHO_L);
    pollUdpAndSerialFastLane();
    distCenterCm = readUltrasonicCm(TRIG_C, ECHO_C);
    pollUdpAndSerialFastLane();
    distRightCm  = readUltrasonicCm(TRIG_R, ECHO_R);
    pollUdpAndSerialFastLane();

    if (leftPwmNow > 0 && rightPwmNow > 0 && distCenterCm < 26) {
      setDifferentialMotors(0, 0, "stop");
    }

    String payload = String("{\"esp32\":true,\"proto\":2,\"left_cm\":") + String(distLeftCm) +
                     ",\"center_cm\":" + String(distCenterCm) +
                     ",\"right_cm\":" + String(distRightCm) +
                     ",\"left_clear\":" + String(cmToClearance(distLeftCm), 2) +
                     ",\"center_clear\":" + String(cmToClearance(distCenterCm), 2) +
                     ",\"right_clear\":" + String(cmToClearance(distRightCm), 2) + "}";
    postJsonToPi("/api/nav/sensor", payload);

    if (ENABLE_TRAY_SENSOR) {
      bool platePresent = (digitalRead(PIN_TRAY) == LOW);
      if (platePresent) {
        trayHadPlate = true;
        plateLiftedAtMs = 0;
      } else if (trayHadPlate) {
        if (plateLiftedAtMs == 0) plateLiftedAtMs = now;
        else if (now - plateLiftedAtMs > 2500) {
          trayHadPlate = false;
          plateLiftedAtMs = 0;
          postJsonToPi("/api/autopilot/pickup_done", "{}");
        }
      }
    }
  }

  if (ENABLE_BAT_ADC && (now - lastBatPostMs >= 30000)) {
    lastBatPostMs = now;
    int raw = analogRead(PIN_BAT_ADC);
    float batV = ((raw / 4095.0f) * 3.3f) * 5.0f;
    postJsonToPi("/api/battery", String("{\"robot_voltage\":") + String(batV, 2) + "}");
  }
}
