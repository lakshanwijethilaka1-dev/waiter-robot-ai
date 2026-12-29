# 🤖 Waiter Robot AI (Raspberry Pi 4/5 + TB6612FNG + OpenCV ArUco + Phone/Tablet UI)

සිංහල සහ ඉංග්‍රීසි හඬ විධාන, OpenCV ArUco 3D Pose Estimation, PID සංචාලනය, HC-SR04 Ultrasonic බාධක හඳුනාගැනීම, සහ **Phone / Tablet** කැමරා හා තිරය මගින් ක්‍රියාත්මක වන සම්පූර්ණ වේටර් රොබෝ පද්ධතිය.

---

## 1. TB6612FNG සහ HC-SR04 වයර් සම්බන්ධ කිරීම (BCM GPIO Pins)

| උපාංගය / Pin | Raspberry Pi Pin (BCM) | විස්තරය |
|---|---|---|
| **TB6612FNG `PWMA`** | `GPIO 12` (Pin 32) | වම් මෝටරයේ වේගය (Hardware PWM0) |
| **TB6612FNG `AIN1`** | `GPIO 5` (Pin 29) | වම් මෝටරයේ දිශාව 1 |
| **TB6612FNG `AIN2`** | `GPIO 6` (Pin 31) | වම් මෝටරයේ දිශාව 2 |
| **TB6612FNG `PWMB`** | `GPIO 13` (Pin 33) | දකුණු මෝටරයේ වේගය (Hardware PWM1) |
| **TB6612FNG `BIN1`** | `GPIO 20` (Pin 38) | දකුණු මෝටරයේ දිශාව 1 |
| **TB6612FNG `BIN2`** | `GPIO 21` (Pin 40) | දකුණු මෝටරයේ දිශාව 2 |
| **TB6612FNG `STBY`** | `GPIO 16` (Pin 36) | Standby Enable (`HIGH` = සක්‍රියයි) |
| **TB6612FNG `VCC` / `GND`** | `3.3V` / `GND` | Logic බල සැපයුම (`VM` සඳහා මෝටර් බැටරිය දෙන්න; GND දෙකම එකට යා කරන්න) |
| **HC-SR04 `TRIG`** | `GPIO 23` (Pin 16) | ඉදිරිපස Ultrasonic Trigger |
| **HC-SR04 `ECHO`** | `GPIO 24` (Pin 18) | ඉදිරිපස Ultrasonic Echo *(1kΩ + 2kΩ voltage divider හරහා 3.3V කර සම්බන්ධ කරන්න)* |

*(වෙනත් GPIO pins භාවිත කරන්නේ නම් `config.py` හෝ `data/runtime_config.json` තුළ පහසුවෙන් වෙනස් කළ හැක.)*

---

## 2. Raspberry Pi (`waiter-robot`) තුළ ස්ථාපනය සහ ක්‍රියාත්මක කිරීම

```bash
bash setup_pi.sh
.venv/bin/python app.py
```

රොබෝවා on කරන සෑම විටම ස්වයංක්‍රීයව start වීමට අවශ්‍ය නම්:
```bash
bash setup_pi.sh --service
```

---

## 3. Phone එකෙන් හෝ Tablet එකෙන් ක්‍රියාත්මක කරන ආකාරය

1. Phone එක හෝ Tablet එක Raspberry Pi එක තිබෙන Wi-Fi ජාලයටම සම්බන්ධ කරන්න.
2. **ArUco මාකර් මුද්‍රණය කරගන්න:** `http://10.101.40.210:8080/markers` වෙත ගොස් **ID 0 (කුස්සිය)** සහ **ID 1–4 (මේස)** මුද්‍රණය කර රොබෝවාගේ කැමරා උසට සවි කරන්න.
3. **රොබෝ තිරය, කැමරාව සහ හඬ සඳහා:** Chrome බ්‍රව්සරයෙන් **`https://10.101.40.210:8443`** වෙත යන්න *(පළමු වර `Advanced -> Proceed` තෝරන්න)*.
4. **`📷 Phone/Tab කැමරාව ON කරන්න`** බොත්තම ඔබා රොබෝවා මත Phone/Tablet එක ඉදිරිපස බලන සේ රඳවන්න.
5. **`🎤 හඬ විධාන`** ඔබා සිංහලෙන් හෝ ඉංග්‍රීසියෙන් කියන්න (නැතිනම් තිරයේ මේස අංකය ඔබන්න):
   - *"මේස අංක 2 වෙත යන්න"* / *"Table 2"*
   - *"කුස්සියට එන්න"* / *"Return to kitchen"*
   - *"නවතින්න"* / *"Stop"*
   - මේසය ළඟට ගිය පසු *"ස්තූතියි"* / *"ගත්තා"* හෝ තිරයේ කොළ පැහැති **ආහාර ලබා ගත්තා** බොත්තම ඔබන්න.
