# 🤖 Waiter Robot AI — Complete Restaurant Automation Suite
*(Raspberry Pi 4/5 + TB6612FNG + HC-SR04 + OpenCV ArUco + Full Phone/Tablet Head Sensors + QR Ordering Webhook Queue)*

---

## 1. Phone එකේ හෝ Tablet එකේ **සියලුම කොටස්** රොබෝවාගේ මුහුණත ලෙස භාවිත වන ආකාරය

රොබෝවාගේ මුහුණතට සවි කරන Phone එකේ හෝ Tablet එකේ **`🚀 රොබෝ මුහුණතේ සියලු සෙන්සර් ON කරන්න`** බොත්තම එක වරක් එබූ විට පහත සියලුම දෘඩාංග කොටස් Wi-Fi (HTTPS/WebSocket) හරහා Raspberry Pi මොළයට සම්බන්ධ වේ:

| Phone / Tablet කොටස | රොබෝවා තුළ ඉටු කරන කාර්යය |
|---|---|
| **📱 Touch Display + Fullscreen + WakeLock** | රොබෝවාගේ ඇස්/මුහුණත පෙන්වීම (නිවී නොයන සේ WakeLock සහිතව), මේසය ළඟදී **"ආහාර ලබා ගත්තා"** බොත්තම සහ තිරයෙන්ම ආහාර ඇණවුම් කිරීමේ මෙනුව. |
| **📷 Camera (Rear / Front)** | තත්පරයට රූප 10+ ක් Raspberry Pi OpenCV වෙත යවා **ArUco 3D දුර/කෝණය** සහ ඉදිරි බිමේ **නිදහස් ඉඩ (Visual Floor Free-Space)** ගණනය කිරීම. |
| **🔦 LED Flashlight (Auto-Torch)** | අවන්හලේ ආලෝකය අඩු වූ විට OpenCV මගින් හඳුනාගෙන ස්වයංක්‍රීයව Phone/Tab ෆ්ලෑෂ් ලයිට් එක දල්වා ArUco මාකර් පැහැදිලිව කියවීම. |
| **🧭 9-Axis IMU (Gyroscope + Compass)** | මිල අධික Wheel Encoders නොමැතිව බාධක මඟහැරීමේදී නිවැරදි අංශක ගණනට (`40°`) හැරවීම සහ තැටියේ ආහාර/බීම නොඉහිරෙන සේ ඇලවීම පරීක්ෂා කිරීම (**Anti-Spill Tilt Guard**). |
| **💥 3-Axis Accelerometer** | රොබෝවා පුටුවක හෝ බාධකයක ගැටුණහොත් (`>= 2.45g` කම්පනයක්) ක්ෂණිකව මෝටර් තිරිංග යොදා හදිසි නැවතුම ක්‍රියාත්මක කිරීම (**Collision Bump Guard**). |
| **🎤 Microphone + Audio dB Meter** | සිංහල (`si-LK`), Singlish සහ English හඬ විධාන ලබාගැනීම හා අවන්හලේ ශබ්ද මට්ටම මැනීම. |
| **🔊 Speaker + WebAudio Synthesizer** | සිංහල හඬ ප්‍රකාශන (`gTTS`) සහ අන්තර්ජාලය නැති විටදී පවා වැඩ කරන WebAudio සීනු/අනතුරු ඇඟවීමේ නාද නිකුත් කිරීම. |
| **🔋 Battery Sensor** | රොබෝ මුහුණතේ Phone/Tab බැටරි ප්‍රතිශතය කුස්සියේ තිරයට (`/kitchen`) සජීවීව පෙන්වීම. |

---

## 2. ROS 2 (Robot Operating System) සහ මෙම Python + OpenCV + Phone-IMU පද්ධතිය අතර වෙනස

| විශේෂාංගය | ROS 2 (`Nav2` + `SLAM Toolbox`) | මෙම Python + OpenCV ArUco + Phone-IMU පද්ධතිය |
|---|---|---|
| **මෘදුකාංග මිල** | නොමිලේ (Open Source) | **100% නොමිලේ (Open Source)** |
| **අමතරව මිලදී ගත යුතු දෘඩාංග** | 2D LiDAR (රු. 25,000+) + Wheel Encoders අවශ්‍යයි | **අමතර කිසිවක් අවශ්‍ය නැත** (Phone/Tab කැමරාව + IMU + HC-SR04 ප්‍රමාණවත්) |
| **Raspberry Pi OS මත බර** | ඉතා ඉහළයි (Ubuntu / Docker + 3–4 GB RAM) | **ඉතා සැහැල්ලුයි** (Raspberry Pi OS 64-bit මත සෘජුවම <250 MB RAM) |
| **අනාගත ROS 2 සහාය** | — | [`ros2_bridge/waiter_ros2_node.py`](ros2_bridge/waiter_ros2_node.py) මගින් පසුව LiDAR සවි කළහොත් ROS 2 `/cmd_vel` වෙත කෙලින්ම සම්බන්ධ කළ හැක! |

---

## 3. ස්වයංක්‍රීය ඇණවුම් Webhook / API සහ පෝලිම් (Queue) ක්‍රියාවලිය

1. **පාරිභෝගික QR මෙනුව (`/menu?table=1` .. `4`):** පාරිභෝගිකයා මේසයේ ඇති QR කේතය scan කර ආහාර තෝරා ඇණවුම් කරයි.
2. **බාහිර POS / Webhook API (`POST /api/webhook/order`):** වෙනත් ඕනෑම ඇණවුම් පද්ධතියකින් JSON Webhook එකක් එවිය හැක:
   ```bash
   curl -X POST http://10.101.40.210:8080/api/webhook/order \
     -H "Content-Type: application/json" \
     -d '{"table_id": 2, "items": [{"name": "Chicken Kottu", "qty": 2}], "auto_dispatch": true}'
   ```
3. **කුස්සියේ තිරය (`/kitchen`):** ඇණවුම් ක්ෂණිකව පෙන්වයි. කෝකියා ආහාරය රොබෝවා මත තබා **`🤖 රොබෝවා යවන්න`** එබූ විට:
   - රොබෝවා කුස්සියේ නිදහස්ව (`IDLE`) සිටී නම් **ස්වයංක්‍රීයව එම මේසය වෙත ගමන් අරඹයි**.
   - රොබෝවා වෙනත් මේසයකට යමින් සිටී නම් **පෝලිමේ (`READY_FOR_ROBOT`) තබාගෙන**, ආපසු කුස්සියට (`ID 0`) පැමිණි සැණින් ඊළඟ ඇණවුම සඳහා පිටත් වේ!

---

## 4. TB6612FNG සහ HC-SR04 වයර් සටහන (BCM GPIO Pins)

| උපාංගය / Pin | Raspberry Pi Pin (BCM) | විස්තරය |
|---|---|---|
| **TB6612FNG `PWMA` / `AIN1` / `AIN2`** | `GPIO 12` / `GPIO 5` / `GPIO 6` | වම් මෝටරය (PWM0 + දිශාව) |
| **TB6612FNG `PWMB` / `BIN1` / `BIN2`** | `GPIO 13` / `GPIO 20` / `GPIO 21` | දකුණු මෝටරය (PWM1 + දිශාව) |
| **TB6612FNG `STBY`** | `GPIO 16` | Standby Enable (`HIGH` = සක්‍රියයි) |
| **HC-SR04 ඉදිරිපස `TRIG` / `ECHO`** | `GPIO 23` / `GPIO 24` | ඉදිරිපස බාධක සෙන්සරය *(ECHO සඳහා 1kΩ+2kΩ voltage divider යොදන්න)* |
| **HC-SR04 වම්/දකුණ (අත්‍යවශ්‍ය නොවේ)** | `ROBOT_US_LEFT_*` / `RIGHT_*` | අමතර පැති සෙන්සර් සවි කළහොත් `config.py` හි සක්‍රිය කළ හැක |

---

## 5. Raspberry Pi (`waiter-robot`) තුළ ස්ථාපනය කිරීම

```bash
git clone https://github.com/lakshanwijethilaka1-dev/waiter-robot-ai.git
cd waiter-robot-ai
bash setup_pi.sh
.venv/bin/python app.py
```

- **රොබෝ මුහුණත (Phone/Tablet Chrome):** `https://10.101.40.210:8443`
- **කුස්සියේ ඇණවුම් පුවරුව:** `http://10.101.40.210:8080/kitchen`
- **පාරිභෝගික QR මෙනුව:** `http://10.101.40.210:8080/menu?table=1`
- **ArUco මාකර් මුද්‍රණය කිරීමට:** `http://10.101.40.210:8080/markers`
