"""회원등록 패널: 회원등록 / 지인등록 / 부계정 등록 버튼으로 서버 닉네임과 역할을 정한다."""

import logging
import math
import re
from dataclasses import dataclass

import discord
from discord import app_commands
from discord.ext import commands

from config import Config

log = logging.getLogger("ghostbot.register")
NO_PING = discord.AllowedMentions.none()

# ------------------------------------------------------------------ 설정 (여기만 고치면 형식이 바뀜)
MEMBER_NICK_FORMAT = "{riot_id} {tier} {lines}"  # 예: Hide on bush#KR1 D MID/TOP
FRIEND_NICK_FORMAT = "{name} 지인"  # name = 소개해준 회원 닉네임
ALT_NICK_FORMAT = "{name} 부계정"  # name = 본계정 이름
LINE_SEPARATOR = "/"  # 주라인과 부라인 사이
NICK_MAX = 32  # 디스코드 서버 닉네임 최대 길이
KAKAO_URL = "https://open.kakao.com/o/p287yCYi"  # 오카방 입장 버튼 링크
MASTER_BAND = 100  # 마스터 점수 구간 크기 (0~100 → M1, 101~200 → M2 ...)

PANEL_TITLE = "📋 롤이방 회원등록"
PANEL_TEXT = """\
아래 버튼을 눌러 등록해주세요!
등록하면 서버 닉네임이 자동으로 바뀝니다. ✨

🙋 **회원등록** : 롤이방 회원
🤝 **지인등록** : 회원의 지인
👥 **부계정 등록** : 회원이 따로 쓰는 디코 부계정
> ⚠️ 롤 부계정이 아니라 **디스코드 계정**이에요! (예: PC·모바일 따로 접속)
💬 **오카방 입장** : 멤버들과 소통하고 빠르게 방소식을 얻고싶다면 입장부탁해주세요.

━━━━━━━━━━━━━━━

🏆 **티어 작성법**
영문 한 글자로 적어주세요. (단계 숫자는 안 적어도 돼요)
> I · B · S · G · P · E · D / GM / C

🧭 **라인 작성법**
모든 라인을 가시는 분은 주라인에 **ALL**이라고 적어주세요.

👑 **마스터 이상**
티어 칸에 **점수(LP)**까지 적어주세요.
> ✅ 예시 : M 250
> ⚠️ M3처럼 적으면 3구간이 아니라 **3점**으로 인식돼서 M1이 돼요!"""

# ------------------------------------------------------------------ 티어 / 라인 규칙
TIER_ALIASES = {
    "I": ["i", "iron", "아이언"],
    "B": ["b", "bronze", "브론즈", "브론"],
    "S": ["s", "silver", "실버"],
    "G": ["g", "gold", "골드"],
    "P": ["p", "plat", "plat.", "platinum", "플레", "플래", "플래티넘", "플레티넘", "플래티늄", "플레티늄"],
    "E": ["e", "emerald", "에메", "에메랄드"],
    "D": ["d", "dia", "diamond", "다이아", "다이아몬드", "다야"],
    "M": ["m", "master", "마스터"],
    "GM": ["gm", "grandmaster", "grandmasters", "그마", "그랜드마스터", "그랜마"],
    "C": ["c", "ch", "chall", "challenger", "챌", "챌린저", "첼", "첼린저"],
}
TIER_LOOKUP = {alias: code for code, aliases in TIER_ALIASES.items() for alias in aliases}

LINE_ALIASES = {
    "TOP": ["top", "탑"],
    "JG": ["jg", "jug", "jungle", "jungler", "정글"],
    "MID": ["mid", "middle", "미드"],
    "AD": ["ad", "adc", "bot", "bottom", "원딜", "바텀", "봇"],
    "SUP": ["sup", "supp", "support", "서폿", "서포터", "서포트"],
    "ALL": ["all", "올", "올라인"],
}
LINE_LOOKUP = {alias: code for code, aliases in LINE_ALIASES.items() for alias in aliases}
LINE_HELP = "TOP / JG / MID / AD / SUP / ALL"
BLANK_WORDS = {"", "-", "x", "없음", "없어요", "none"}  # 부라인 칸에 '없음' 뜻으로 적는 말

MASTER_NEEDS_SCORE = "마스터는 점수(LP)까지 적어주세요. 예: M 250"
ALL_ONLY_MAIN = "ALL은 주라인에만 적어주세요"


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def parse_tier(text: str) -> str:
    """티어 입력을 표기(D, M3, GM ...)로 바꾼다. 알 수 없으면 ValueError(안내 문구)."""
    raw = _squash(text)
    raw = re.sub(r"(점|lp)$", "", raw)
    m = re.fullmatch(r"(\D+?)(\d*)", raw)
    code = TIER_LOOKUP.get(m.group(1)) if m else None
    if code is None:
        shown = (text or "").strip() or "(빈칸)"
        raise ValueError(f"티어를 알 수 없어요: `{shown}` (예: D, P, G / 마스터는 M 250)")
    digits = m.group(2)
    if code != "M":
        return code  # 단계 숫자는 버린다
    if not digits:
        raise ValueError(MASTER_NEEDS_SCORE)
    score = int(digits)
    return f"M{max(1, math.ceil(score / MASTER_BAND))}"


def parse_line(text: str, label: str) -> str | None:
    """라인 입력을 코드(TOP, JG ...)로 바꾼다. 빈칸이면 None, 알 수 없으면 ValueError."""
    raw = _squash(text)
    if raw in BLANK_WORDS:
        return None
    code = LINE_LOOKUP.get(raw)
    if code is None:
        raise ValueError(f"{label}을 알 수 없어요: `{text.strip()}` ({LINE_HELP} 중에서 적어주세요)")
    return code


def parse_riot_id(text: str) -> str:
    """'닉네임#태그'를 다듬는다. 형식이 틀리면 ValueError."""
    name, sep, tag = re.sub(r"\s+", " ", text or "").strip().partition("#")
    name, tag = name.strip(), tag.strip().replace(" ", "")
    if not sep or not name or not tag or "#" in tag:
        raise ValueError("닉네임#태그 형식으로 적어주세요. 예) Hide on bush#KR1")
    return f"{name}#{tag}"


@dataclass
class Registration:
    nickname: str | None
    errors: list[str]


def _check_length(nick: str, errors: list[str]) -> str | None:
    if errors:
        return None
    if len(nick) > NICK_MAX:
        errors.append(f"서버 닉네임은 {NICK_MAX}자까지만 돼요. 지금 {len(nick)}자예요: `{nick}`\n"
                      f"닉네임#태그 부분을 줄여서 다시 등록해주세요.")
        return None
    return nick


def build_member(riot_id: str, tier: str, main: str, sub: str = "") -> Registration:
    """회원등록 입력 4칸을 모두 검사한다. 틀린 항목은 errors에 한꺼번에 모은다."""
    errors: list[str] = []
    values = {}
    for key, fn in (("riot_id", lambda: parse_riot_id(riot_id)), ("tier", lambda: parse_tier(tier))):
        try:
            values[key] = fn()
        except ValueError as e:
            errors.append(str(e))

    main_code = sub_code = None
    try:
        main_code = parse_line(main, "주라인")
        if main_code is None:
            errors.append(f"주라인을 적어주세요 ({LINE_HELP})")
    except ValueError as e:
        errors.append(str(e))
    try:
        sub_code = parse_line(sub, "부라인")
        if sub_code == "ALL":
            errors.append(ALL_ONLY_MAIN)
    except ValueError as e:
        errors.append(str(e))

    if errors:
        return Registration(None, errors)
    lines = main_code
    if main_code != "ALL" and sub_code and sub_code != main_code:
        lines = f"{main_code}{LINE_SEPARATOR}{sub_code}"
    nick = MEMBER_NICK_FORMAT.format(riot_id=values["riot_id"], tier=values["tier"], lines=lines)
    return Registration(_check_length(nick, errors), errors)


def parse_name(text: str) -> str:
    """이름만 받는다. 태그(#...)를 붙여 적어도 떼어낸다. 비어 있으면 ValueError."""
    name = re.sub(r"\s+", " ", (text or "").split("#")[0]).strip()
    if not name:
        raise ValueError("이름을 적어주세요.")
    return name


def build_simple(name: str, fmt: str) -> Registration:
    errors: list[str] = []
    try:
        nick = fmt.format(name=parse_name(name))
    except ValueError as e:
        return Registration(None, [str(e)])
    if len(nick) > NICK_MAX:
        errors.append(f"서버 닉네임은 {NICK_MAX}자까지만 돼요. 지금 {len(nick)}자예요: `{nick}`\n"
                      f"이름을 줄여서 다시 등록해주세요.")
        return Registration(None, errors)
    return Registration(nick, errors)


# ------------------------------------------------------------------ 디스코드 화면
KIND_MEMBER, KIND_FRIEND, KIND_ALT = "회원등록", "지인등록", "부계정 등록"
RIOT_PLACEHOLDER = "예) Hide on bush#KR1"


class MemberModal(discord.ui.Modal, title="회원등록"):
    riot_id = discord.ui.TextInput(label="닉네임#태그", placeholder=RIOT_PLACEHOLDER, max_length=40)
    tier = discord.ui.TextInput(label="티어", placeholder="예) D, P, G / 마스터는 점수까지: M 250", max_length=20)
    main = discord.ui.TextInput(label="주라인", placeholder="TOP / JG / MID / AD / SUP (모든 라인이면 ALL)",
                                max_length=10)
    sub = discord.ui.TextInput(label="부라인 (선택)", placeholder="주라인이 ALL이면 비워두세요",
                               required=False, max_length=10)

    def __init__(self, cog: "RegisterCog"):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        reg = build_member(self.riot_id.value, self.tier.value, self.main.value, self.sub.value)
        await self.cog.finish(interaction, KIND_MEMBER, reg, self.cog.cfg.member_role_id)


class FriendModal(discord.ui.Modal, title="지인등록"):
    referrer = discord.ui.TextInput(label="소개해준 회원 닉네임", placeholder="예) Hide on bush", max_length=30)

    def __init__(self, cog: "RegisterCog"):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        reg = build_simple(self.referrer.value, FRIEND_NICK_FORMAT)
        extra = self.cog.who(interaction, self.referrer.value, reg, "소개 회원")
        await self.cog.finish(interaction, KIND_FRIEND, reg, self.cog.cfg.friend_role_id, extra=extra)


class AltModal(discord.ui.Modal, title="부계정 등록"):
    """폰·PC에서 따로 접속하는 디스코드 부계정."""
    main_name = discord.ui.TextInput(label="본계정 이름", placeholder="예) Hide on bush", max_length=30)

    def __init__(self, cog: "RegisterCog"):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        reg = build_simple(self.main_name.value, ALT_NICK_FORMAT)
        extra = self.cog.who(interaction, self.main_name.value, reg, "본계정")
        await self.cog.finish(interaction, KIND_ALT, reg, self.cog.cfg.alt_role_id, extra=extra)


def find_member_by_name(guild: discord.Guild, name: str, exclude_id: int) -> discord.Member | None:
    """서버 닉네임이 '이름', '이름#태그 ...', '이름 ...'으로 시작하는 회원(지인·부계정 제외)을 찾는다."""
    key = name.lower()
    for m in guild.members:
        dn = m.display_name.lower()
        if m.id == exclude_id or m.bot or "부계정" in dn or "지인" in dn:
            continue
        if dn == key or dn.startswith(key + "#") or dn.startswith(key + " "):
            return m
    return None


class RegisterPanel(discord.ui.View):
    """봇이 재시작해도 버튼이 계속 동작하도록 timeout=None + 고정 custom_id 사용."""

    def __init__(self, cog: "RegisterCog"):
        super().__init__(timeout=None)
        self.cog = cog
        # 링크 버튼: 누르면 봇을 거치지 않고 바로 오카방 링크가 열림
        self.add_item(discord.ui.Button(label="오카방 입장", emoji="💬", url=KAKAO_URL))

    @discord.ui.button(label="회원등록", emoji="🙋", style=discord.ButtonStyle.primary, custom_id="register:member")
    async def member_button(self, interaction: discord.Interaction, _):
        await interaction.response.send_modal(MemberModal(self.cog))

    @discord.ui.button(label="지인등록", emoji="🤝", style=discord.ButtonStyle.secondary, custom_id="register:friend")
    async def friend_button(self, interaction: discord.Interaction, _):
        await interaction.response.send_modal(FriendModal(self.cog))

    @discord.ui.button(label="부계정 등록", emoji="👥", style=discord.ButtonStyle.secondary, custom_id="register:alt")
    async def alt_button(self, interaction: discord.Interaction, _):
        await interaction.response.send_modal(AltModal(self.cog))


def panel_embed() -> discord.Embed:
    return discord.Embed(title=PANEL_TITLE, description=PANEL_TEXT, color=discord.Color.blurple())


class RegisterCog(commands.Cog):
    def __init__(self, bot: commands.Bot, cfg: Config):
        self.bot = bot
        self.cfg = cfg
        self.admin_role_ids = frozenset({cfg.admin_role_id}) | cfg.vip_admin_role_ids

    async def cog_load(self):
        self.bot.add_view(RegisterPanel(self))  # 예전에 올린 패널의 버튼도 다시 연결

    @property
    def registration_role_ids(self) -> set[int]:
        return {r for r in (self.cfg.member_role_id, self.cfg.friend_role_id, self.cfg.alt_role_id) if r}

    async def finish(self, interaction: discord.Interaction, kind: str, reg: Registration,
                     role_id: int | None, extra: str | None = None):
        if reg.errors:
            text = "❌ 입력을 확인해주세요.\n" + "\n".join(f"• {e}" for e in reg.errors)
            return await interaction.response.send_message(text, ephemeral=True)

        member = interaction.user
        if not isinstance(member, discord.Member):
            return await interaction.response.send_message("서버 안에서만 등록할 수 있어요.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        problems = []

        try:
            await member.edit(nick=reg.nickname, reason=kind)
        except discord.Forbidden:
            if member.id == member.guild.owner_id:
                problems.append("서버 주인의 닉네임은 봇이 바꿀 수 없어요. 직접 바꿔주세요.")
            else:
                problems.append("닉네임을 바꿀 권한이 없어요. 운영진에게 알려주세요. (봇 권한: 별명 관리, 봇 역할 위치)")
        except discord.HTTPException as e:
            problems.append(f"닉네임을 바꾸지 못했어요: {e.text or e}")

        guild = member.guild
        give = guild.get_role(role_id) if role_id else None
        # 등록 역할 세 개는 하나만 갖도록, 나머지와 '빼는 역할'은 회수
        remove_ids = (self.registration_role_ids | set(self.cfg.register_remove_role_ids)) - {role_id}
        remove = [r for r in member.roles if r.id in remove_ids]
        if role_id and give is None:
            problems.append("지급할 역할을 찾을 수 없어요. 운영진에게 알려주세요.")
        try:
            if give and give not in member.roles:
                await member.add_roles(give, reason=kind)
            if remove:
                await member.remove_roles(*remove, reason=kind)
        except discord.Forbidden:
            problems.append("역할을 바꿀 권한이 없어요. 운영진에게 알려주세요. (봇 역할을 등록 역할보다 위로)")
        except discord.HTTPException as e:
            problems.append(f"역할을 바꾸지 못했어요: {e.text or e}")

        if problems:
            text = f"⚠️ {kind}을 일부만 마쳤어요.\n" + "\n".join(f"• {p}" for p in problems)
        else:
            text = f"✅ {kind} 완료! 서버 닉네임: `{reg.nickname}`"
        await interaction.followup.send(text, ephemeral=True)
        await self.send_log(f"📝 {member.mention} {kind}: `{reg.nickname}`"
                            + (f" · {extra}" if extra else "")
                            + (f"\n⚠️ {' / '.join(problems)}" if problems else ""))
        log.info("%s %s: %s %s", member, kind, reg.nickname, problems or "")

    def who(self, interaction: discord.Interaction, name: str, reg: Registration, label: str) -> str | None:
        """로그에 남길 '본계정/소개 회원: @멤버'. 서버에서 못 찾으면 그렇다고 적는다."""
        if not reg.nickname or interaction.guild is None:
            return None
        m = find_member_by_name(interaction.guild, parse_name(name), interaction.user.id)
        return f"{label}: {m.mention}" if m else f"{label}: 서버에서 못 찾음 (이름 확인 필요)"

    async def send_log(self, text: str):
        if not self.cfg.register_log_channel_id:
            return
        channel = self.bot.get_channel(self.cfg.register_log_channel_id)
        if channel is None:
            return
        try:
            await channel.send(text, allowed_mentions=NO_PING)
        except discord.HTTPException as e:
            log.warning("등록 로그를 남기지 못함: %s", e)

    @app_commands.command(name="등록패널", description="이 채널에 회원등록 버튼 패널을 올립니다 (운영진 전용)")
    @app_commands.guild_only()
    async def post_panel(self, interaction: discord.Interaction):
        user = interaction.user
        if not isinstance(user, discord.Member) or not any(r.id in self.admin_role_ids for r in user.roles):
            return await interaction.response.send_message("⛔ 이 명령어는 운영진만 사용할 수 있습니다.",
                                                           ephemeral=True)
        try:
            await interaction.channel.send(embed=panel_embed(), view=RegisterPanel(self))
        except discord.Forbidden:
            return await interaction.response.send_message(
                "이 채널에 메시지를 보낼 권한이 없어요. 봇에게 메시지 보내기·링크 임베드 권한을 주세요.", ephemeral=True)
        await interaction.response.send_message("✅ 등록 패널을 올렸어요. 이전 패널이 있으면 지워도 돼요.",
                                                ephemeral=True)
