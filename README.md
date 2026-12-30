# Raspbot V2 Base Firmware (Linux + Python)

HINT 2기 자율주행 비교 프로젝트(Rule-based vs E2E)를 위한 **Raspbot V2 + Raspberry Pi 5** Base 제어·튜닝·웹 원격 주행 패키지입니다.

## 주요 기능
- **메카넘 휠 제어 & 3단 속도 프리셋(`low` / `mid` / `high`):** 속도별로 전진 최대 PWM과 조향 게인(`steering_gain`)을 독립 튜닝
- **배선 점검 & 4바퀴 개별 보정:** M1~M4 0.5초 개별 테스트, 방향 반전(`motor_invert`), 직진 트림(`motor_trim`), 데드존(`deadzone_pwm`), 전체 최대 PWM 상한(`global_max_pwm`)
- **PTZ 2축 서보 튜닝:** Pan 영점 보정(0~180°), Tilt 물리 파손 방지 강제 제한(0~110°), 카메라 중앙 십자선·격자 가이드라인
- **State Machine & 수신호 훅:** `NORMAL` / `PAUSED` / `AUTO_RULE` / `AUTO_E2E` / `ESTOP` — 모든 모드 전환 시 모터 즉시 정지, `apply_gesture("STOP" | "GO")` 4프레임 디바운싱 훅 내장
- **Fail-safe 안전 정지:** 0.4초 통신 워치독 타임아웃, WebSocket 끊김, 탭 전환, `Ctrl+C`, 본체 `KEY1`(GPIO 18) 입력 시 모터 PWM 0 강제 정지
- **오프라인 스마트폰 웹 컨트롤러:** 외부 CDN 없이 로컬 Wi-Fi/핫스팟 환경에서 모바일 터치 조이스틱 + PC 키보드(WASD/방향키, Space 비상정지) 지원

## 1. 오늘 PC에서 먼저 테스트하기 (`--mock` 모드)
```bash
pip install -r requirements.txt
python3 -m unittest discover -s tests -v   # 또는 pytest -v
python3 main.py --mock
```
브라우저에서 `http://localhost:8000` (같은 와이파이 폰에서는 `http://<내PC_IP>:8000`)으로 접속해 조이스틱, 모드 전환, 튜닝 슬라이더를 미리 테스트할 수 있습니다.

## 2. 내일 Raspberry Pi 5 실기 세팅 & 실행
1. **I2C 활성화:** `sudo raspi-config` → `Interface Options` → `I2C` → `Enable` → 재부팅
2. **Yahboom `Raspbot_Lib` 확인:** 공식 이미지 또는 `Raspbot_Lib.py`가 `/home/pi/Raspbot/raspbot` 또는 현재 폴더에 있는지 확인
3. **공중 부양 후 실행 (반드시 바퀴를 띄워놓고 시작!):**
```bash
pip install -r requirements.txt
python3 main.py
```
4. **스마트폰 접속:** 터미널에 출력된 `http://<라즈파이_IP>:8000`으로 접속 → **튜닝 탭**에서 M1~M4 개별 0.5초 테스트 → 직진 트림·조향·PTZ 맞추고 **`config.json 영구 저장`** 클릭!
