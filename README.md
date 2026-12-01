# 롤이방 유령멤버 관리 봇

음성채널 활동을 기록하다가, 45일 동안 활동이 없는 클랜원을 유령멤버로 자동 분류하는 디스코드 봇입니다.
멤버를 자동으로 퇴장시키지는 않습니다.

## 동작 규칙

- **활동 인정**: 음성채널에 한 번 접속해 있는 동안 5분 이상 머물면 활동으로 인정합니다.
  - 음성채널끼리 옮겨 다녀도 접속 시간이 이어집니다.
  - 음성채널에서 완전히 나가면 접속 시간이 처음부터 다시 시작됩니다.
  - 서버의 AFK(잠수) 채널에 있는 시간은 활동으로 치지 않습니다. 설정에서 바꿀 수 있습니다.
- **마지막 활동일**: 5분을 채운 순간에 기록하고, 음성채널에서 나갈 때 나간 시각으로 한 번 더 갱신합니다.
- **유령멤버 분류**: 매일 한국 시간 오전 6시에 확인합니다. 아래 두 날짜 중 더 늦은 날로부터 **45일 이상**(날짜 단위) 지나면 유령멤버가 됩니다.
  - 마지막 활동일
  - 관리 시작일: 봇 도입일, 또는 클랜원 역할을 받은 날
- **자동 해제**: 유령멤버도 다시 5분 이상 접속하면 그 즉시 해제됩니다.
- **관리 대상**: `CLAN_ROLE_ID`를 비워두면 서버의 모든 멤버(봇 제외)를 관리합니다. 역할 ID를 넣으면 그 역할이 있는 멤버만 관리하고, 쉼표로 여러 개를 넣을 수도 있습니다.
- **역할 제거**: 클랜원 역할이 빠지면 관리 대상에서 빠집니다. 나중에 역할을 다시 받으면 그날부터 다시 셉니다.
- **서버 퇴장**: 서버를 나간 멤버의 기록은 삭제합니다.
- **봇 재시작**: 접속 시간은 30초마다 저장됩니다. 봇이 다시 켜지면 그때 음성채널에 있는 사람의 세션을 이어서 측정합니다. 봇이 꺼져 있던 시간은 접속 시간에 넣지 않습니다.
- `/유령멤버`: 관리자 역할이 있는 사람만 쓸 수 있습니다. 결과는 명령어를 쓴 사람에게만 보이며, 10명씩 페이지를 나눠 보여줍니다.
- `/특정멤버활동 멤버`: 멤버 이름을 입력해 검색하고 고르면, 그 멤버의 활동 기록을 보여줍니다. 관리자 전용이며 결과는 명령어를 쓴 사람에게만 보입니다.
  - 보여주는 항목: 상태(정상/유령), 마지막 활동 시각, 미활동 일수, 관리 시작일
  - 정상 멤버는 유령멤버까지 남은 일수, 유령멤버는 분류일을 보여줍니다.
  - 지금 음성채널에 있으면 어느 채널에 몇 분째 접속 중인지도 보여줍니다.

## 1. 디스코드 개발자 포털 설정

1. https://discord.com/developers/applications 에서 **New Application**을 누릅니다.
2. **Bot** 메뉴에서 **Reset Token**을 눌러 토큰을 복사합니다. 이 토큰은 절대 다른 사람에게 보여주면 안 됩니다.
3. 같은 페이지에서 **SERVER MEMBERS INTENT**를 켭니다. 필수입니다.
   - 음성 상태(Voice States) 인텐트는 기본으로 켜져 있어서 따로 설정할 필요가 없습니다.
4. **OAuth2 → URL Generator**에서 아래처럼 고릅니다.
   - Scopes: `bot`, `applications.commands`
   - Bot Permissions: `View Channels`, `Send Messages`, `Embed Links`
5. 만들어진 URL로 봇을 롤이방 서버에 초대합니다.
6. 비공개 음성채널이 있다면, 봇이 그 채널도 볼 수 있게 권한을 줍니다. 봇이 볼 수 없는 채널의 활동은 기록되지 않습니다.

ID 복사 방법: 디스코드 **설정 → 고급 → 개발자 모드**를 켠 다음, 서버/역할/채널을 우클릭해서 **ID 복사**를 누릅니다.

## 2. 실행

```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env              # .env를 열어 토큰과 ID 입력
python bot.py
```

테스트 실행: `pip install -r requirements-dev.txt && python -m pytest`

## 3. 24시간 실행 (서버 배포)

봇이 꺼져 있는 동안의 음성 활동은 기록되지 않기 때문에, 항상 켜져 있는 서버에서 돌려야 합니다.
리눅스 서버(우분투 기준)에서는 이렇게 설정합니다.

```bash
git clone <저장소 주소> ~/ghost-bot && cd ~/ghost-bot
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env && nano .env
sudo cp deploy/ghostbot.service /etc/systemd/system/
sudo systemctl enable --now ghostbot   # 서버가 재부팅되거나 봇에 오류가 나도 자동으로 다시 켜짐
journalctl -u ghostbot -f              # 로그 보기
```

`deploy/ghostbot.service` 안의 사용자 이름(`ubuntu`)과 경로는 서버 환경에 맞게 고쳐서 쓰세요.

## 파일 구성

| 파일 | 설명 |
|---|---|
| `bot.py` | 디스코드 이벤트 처리, `/유령멤버` 명령어 |
| `tracker.py` | 접속 시간 측정, 유령멤버 분류 로직 |
| `storage.py` | SQLite 데이터베이스 (`members`, `voice_sessions` 테이블) |
| `config.py` | `.env` 설정 읽기 |
| `tests/` | 명세서 예시 기반 테스트 |
