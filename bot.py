"""롤이방 유령멤버 관리 봇"""

import logging
import math
from datetime import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import KST, load_config
from storage import Store
from tracker import VoiceTracker, baseline, classify, inactive_days, utcnow
from register import RegisterCog
from vip_cog import VipCog
from vip_service import VipService

log = logging.getLogger("ghostbot")

cfg = load_config()
store = Store(cfg.db_path, cfg.guild_id)
tracker = VoiceTracker(store, threshold_seconds=cfg.activity_minutes * 60)

intents = discord.Intents.default()  # guilds, voice_states 포함
intents.members = True  # 특권 인텐트: 개발자 포털에서 SERVER MEMBERS INTENT 활성화 필요

bot = commands.Bot(command_prefix=commands.when_mentioned, intents=intents)
PAGE_SIZE = 10


# ------------------------------------------------------------------ helpers
def is_clan_member(member: discord.Member) -> bool:
    if member.bot:
        return False
    if not cfg.clan_role_ids:  # 클랜원 역할을 지정하지 않으면 모든 멤버가 대상
        return True
    return any(r.id in cfg.clan_role_ids for r in member.roles)


def voice_channel_id(member: discord.Member, state: discord.VoiceState | None) -> int | None:
    """활동으로 인정되는 음성채널이면 채널 ID, 아니면 None (미접속 또는 AFK 채널)."""
    if state is None or state.channel is None:
        return None
    afk = member.guild.afk_channel
    if cfg.exclude_afk and afk and state.channel.id == afk.id:
        return None
    return state.channel.id


def get_guild() -> discord.Guild | None:
    return bot.get_guild(cfg.guild_id)


def sync_members(guild: discord.Guild) -> None:
    """봇 시작 시 DB와 서버 상태를 맞춘다 (봇이 꺼져 있던 동안의 가입/퇴장/역할 변경 반영)."""
    now = utcnow()
    current_ids = set()
    for m in guild.members:
        current_ids.add(m.id)
        if is_clan_member(m):
            store.track(m.id, m.joined_at, now)
        elif (row := store.get_member(m.id)) and row.is_tracked:
            store.untrack(m.id)
    for user_id in store.all_member_ids() - current_ids:
        store.delete_member(user_id)  # 서버를 떠난 멤버

    in_voice = {}
    for m in guild.members:
        if is_clan_member(m) and (ch := voice_channel_id(m, m.voice)):
            in_voice[m.id] = ch
    tracker.recover(in_voice)
    log.info("멤버 동기화 완료: 클랜원 %d명, 음성채널 접속 중 %d명", len(store.tracked_members()), len(in_voice))


def run_classify() -> None:
    result = classify(store, cfg.ghost_days, utcnow())
    log.info("유령멤버 분류: 신규 %d명, 해제 %d명", len(result.new_ghosts), len(result.recovered))


# ------------------------------------------------------------------ lifecycle
@bot.event
async def setup_hook():
    await bot.add_cog(VipCog(bot, cfg, VipService(store.conn, cfg.guild_id)))
    await bot.add_cog(RegisterCog(bot, cfg))
    guild = discord.Object(id=cfg.guild_id)
    bot.tree.copy_global_to(guild=guild)
    await bot.tree.sync(guild=guild)


@bot.event
async def on_ready():
    guild = get_guild()
    if guild is None:
        log.error("GUILD_ID(%s) 서버를 찾을 수 없어요. 봇이 서버에 초대되었는지 확인해주세요.", cfg.guild_id)
        return
    sync_members(guild)
    run_classify()
    if not voice_tick.is_running():
        voice_tick.start()
    if not daily_classify.is_running():
        daily_classify.start()
    log.info("%s 준비 완료 (서버: %s)", bot.user, guild.name)


@tasks.loop(seconds=30)
async def voice_tick():
    tracker.tick()


@tasks.loop(time=time(hour=cfg.daily_check_hour_kst, tzinfo=KST))
async def daily_classify():
    run_classify()


# ------------------------------------------------------------------ events
@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    if member.guild.id != cfg.guild_id or not is_clan_member(member):
        return
    store.track(member.id, member.joined_at, utcnow())  # 이미 관리 중이면 변화 없음
    was = voice_channel_id(member, before)
    now = voice_channel_id(member, after)
    if was is None and now is not None:
        tracker.join(member.id, now)
    elif was is not None and now is None:
        tracker.leave(member.id)
    elif was is not None and now is not None and was != now:
        tracker.move(member.id, now)


@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    if after.guild.id != cfg.guild_id:
        return
    had, has = is_clan_member(before), is_clan_member(after)
    if not had and has:  # 클랜원 역할 부여 → 이날부터 관리 시작
        store.track(after.id, after.joined_at, utcnow())
        if ch := voice_channel_id(after, after.voice):
            tracker.join(after.id, ch)
    elif had and not has:  # 클랜원 역할 제거 → 관리 대상 제외
        tracker.drop(after.id)
        store.untrack(after.id)


@bot.event
async def on_member_remove(member: discord.Member):
    if member.guild.id == cfg.guild_id:
        store.delete_member(member.id)


# ------------------------------------------------------------------ 관리자 명령어 공통
def format_date(dt) -> str:
    return dt.astimezone(KST).strftime("%Y-%m-%d") if dt else "기록 없음"


def format_datetime(dt) -> str:
    return dt.astimezone(KST).strftime("%Y-%m-%d %H:%M") if dt else "기록 없음"


async def check_admin(interaction: discord.Interaction) -> bool:
    """관리자 역할과 관리자 채널을 확인하고, 통과하지 못하면 거부 메시지를 보낸다."""
    user = interaction.user
    if not isinstance(user, discord.Member) or not any(r.id == cfg.admin_role_id for r in user.roles):
        await interaction.response.send_message("⛔ 이 명령어는 관리자만 사용할 수 있습니다.", ephemeral=True)
        return False
    if cfg.admin_channel_id and interaction.channel_id != cfg.admin_channel_id:
        await interaction.response.send_message(
            f"⛔ 이 명령어는 <#{cfg.admin_channel_id}> 채널에서만 사용할 수 있습니다.", ephemeral=True)
        return False
    return True


# ------------------------------------------------------------------ /유령멤버


class GhostPager(discord.ui.View):
    def __init__(self, rows: list[str], total: int):
        super().__init__(timeout=300)
        self.rows = rows
        self.total = total
        self.page = 0
        self.pages = max(1, math.ceil(len(rows) / PAGE_SIZE))
        self._refresh()

    def embed(self) -> discord.Embed:
        chunk = self.rows[self.page * PAGE_SIZE:(self.page + 1) * PAGE_SIZE]
        e = discord.Embed(title="👻 유령멤버 목록", description="\n\n".join(chunk), color=discord.Color.dark_grey())
        e.set_footer(text=f"관리자 전용 · 총 {self.total}명 · {self.page + 1}/{self.pages} 페이지 · "
                          f"{cfg.ghost_days}일 이상 미활동")
        return e

    def _refresh(self):
        self.prev_button.disabled = self.page == 0
        self.next_button.disabled = self.page >= self.pages - 1

    @discord.ui.button(label="◀ 이전", style=discord.ButtonStyle.secondary)
    async def prev_button(self, interaction: discord.Interaction, _):
        self.page -= 1
        self._refresh()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="다음 ▶", style=discord.ButtonStyle.secondary)
    async def next_button(self, interaction: discord.Interaction, _):
        self.page += 1
        self._refresh()
        await interaction.response.edit_message(embed=self.embed(), view=self)


@bot.tree.command(name="유령멤버", description="45일 이상 음성채널 활동이 없는 클랜원 목록을 조회합니다 (관리자 전용)")
@app_commands.guild_only()
async def ghost_list(interaction: discord.Interaction):
    if not await check_admin(interaction):
        return

    now = utcnow()
    ghosts = [m for m in store.tracked_members() if m.ghost_status]
    if not ghosts:
        return await interaction.response.send_message("현재 유령멤버가 없습니다.", ephemeral=True)

    ghosts.sort(key=lambda m: baseline(m))  # 기준일이 오래될수록(미활동 기간이 길수록) 앞
    rows = []
    for i, m in enumerate(ghosts, start=1):
        dm = interaction.guild.get_member(m.user_id)
        name = discord.utils.escape_markdown(dm.display_name) if dm else "(알 수 없음)"
        last = format_date(m.last_activity_at)
        if m.last_activity_at is None:
            last += f" (관리 시작 {format_date(m.tracked_since)})"
        rows.append(
            f"**{i}. {name}**  `{m.user_id}`\n"
            f"마지막 활동: {last} · 미활동 **{inactive_days(m, now)}일** · 분류일: {format_date(m.ghost_since)}"
        )

    view = GhostPager(rows, len(ghosts))
    if view.pages == 1:
        await interaction.response.send_message(embed=view.embed(), ephemeral=True)
    else:
        await interaction.response.send_message(embed=view.embed(), view=view, ephemeral=True)


# ------------------------------------------------------------------ /특정멤버활동
@bot.tree.command(name="특정멤버활동", description="선택한 멤버의 마지막 음성채널 활동 기록을 조회합니다 (관리자 전용)")
@app_commands.describe(멤버="조회할 멤버 (이름을 입력해 검색)")
@app_commands.guild_only()
async def member_activity(interaction: discord.Interaction, 멤버: discord.Member):
    if not await check_admin(interaction):
        return

    name = discord.utils.escape_markdown(멤버.display_name)
    m = store.get_member(멤버.id)
    if 멤버.bot or m is None or not m.is_tracked:
        return await interaction.response.send_message(
            f"**{name}**님은 클랜원 역할이 없어 활동을 기록하지 않는 멤버입니다.", ephemeral=True)

    now = utcnow()
    days = inactive_days(m, now)
    if m.ghost_status:
        status, color = "👻 유령멤버", discord.Color.dark_grey()
    else:
        status, color = "✅ 정상 활동", discord.Color.green()

    e = discord.Embed(title=f"{name}님의 활동 기록", color=color)
    e.set_thumbnail(url=멤버.display_avatar.url)
    e.add_field(name="상태", value=status, inline=True)
    e.add_field(name="미활동 기간", value=f"{days}일", inline=True)
    e.add_field(name="사용자 ID", value=f"`{멤버.id}`", inline=True)
    e.add_field(name="마지막 활동", value=format_datetime(m.last_activity_at), inline=True)
    e.add_field(name="관리 시작일", value=format_date(m.tracked_since), inline=True)
    if m.ghost_status:
        e.add_field(name="유령멤버 분류일", value=format_date(m.ghost_since), inline=True)
    else:
        e.add_field(name="유령멤버까지", value=f"{max(0, cfg.ghost_days - days)}일 남음", inline=True)

    session = store.get_session(멤버.id)
    if session:
        minutes = int(tracker.elapsed(session, now) // 60)
        e.add_field(name="현재 상태", value=f"🎙️ <#{session.current_channel_id}> 접속 중 ({minutes}분째)", inline=False)

    e.set_footer(text="관리자 전용 · 한국 시간 기준 · 봇이 켜져 있는 동안의 활동만 기록됩니다")
    await interaction.response.send_message(embed=e, ephemeral=True)


if __name__ == "__main__":
    discord.utils.setup_logging(level=logging.INFO)
    try:
        bot.run(cfg.token, log_handler=None)
    finally:
        store.close()
