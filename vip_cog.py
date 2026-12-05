"""VIP 자동 역할 관리: 디스코드 명령어, 로그 채널, 누적 현황 메시지, 매월 1일 자동 정산."""

import asyncio
import logging
import math
from datetime import date, time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from config import KST, Config
from vip_service import (RoleChange, VipService, add_months, month_end, parse_date, parse_month,
                         short_date, won)

log = logging.getLogger("ghostbot.vip")
NO_PING = discord.AllowedMentions.none()  # 로그·현황에서 멘션 알림이 가지 않게
STATUS_MAX_ROWS = 30


def chunk_lines(lines: list[str], limit: int = 1900) -> list[str]:
    chunks, cur = [], ""
    for line in lines:
        if cur and len(cur) + len(line) + 1 > limit:
            chunks.append(cur)
            cur = ""
        cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return chunks


class LinePager(discord.ui.View):
    """줄 목록을 10줄씩 넘겨 보는 임베드."""

    def __init__(self, title: str, lines: list[str], footer: str, per_page: int = 10):
        super().__init__(timeout=300)
        self.title, self.lines, self.footer, self.per_page = title, lines, footer, per_page
        self.page = 0
        self.pages = max(1, math.ceil(len(lines) / per_page))
        self._refresh()

    def embed(self) -> discord.Embed:
        chunk = self.lines[self.page * self.per_page:(self.page + 1) * self.per_page]
        e = discord.Embed(title=self.title, description="\n".join(chunk), color=discord.Color.gold())
        e.set_footer(text=f"{self.footer} · {self.page + 1}/{self.pages} 페이지")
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

    async def send(self, interaction: discord.Interaction):
        if self.pages == 1:
            await interaction.response.send_message(embed=self.embed(), ephemeral=True)
        else:
            await interaction.response.send_message(embed=self.embed(), view=self, ephemeral=True)


class VipCog(commands.Cog):
    def __init__(self, bot: commands.Bot, cfg: Config, service: VipService):
        self.bot = bot
        self.cfg = cfg
        self.svc = service
        self.admin_role_ids = cfg.vip_admin_role_ids or frozenset({cfg.admin_role_id})
        self._status_lock = asyncio.Lock()
        self._settle_lock = asyncio.Lock()

    async def cog_load(self):
        self.hourly.start()
        self.midnight.start()

    async def cog_unload(self):
        self.hourly.cancel()
        self.midnight.cancel()

    # ------------------------------------------------------------ helpers
    @property
    def guild(self) -> discord.Guild | None:
        return self.bot.get_guild(self.cfg.guild_id)

    def vip_role(self) -> discord.Role | None:
        role_id = self.svc.int_setting("vip_role_id")
        return self.guild.get_role(role_id) if role_id and self.guild else None

    def _channel(self, key: str) -> discord.TextChannel | None:
        channel_id = self.svc.int_setting(key)
        return self.guild.get_channel(channel_id) if channel_id and self.guild else None

    async def check_admin(self, interaction: discord.Interaction) -> bool:
        user = interaction.user
        if isinstance(user, discord.Member) and any(r.id in self.admin_role_ids for r in user.roles):
            return True
        await interaction.response.send_message("⛔ 이 명령어는 운영진만 사용할 수 있습니다.", ephemeral=True)
        return False

    async def send_log(self, lines: list[str] | str):
        channel = self._channel("log_channel_id")
        if channel is None:
            return
        if isinstance(lines, str):
            lines = [lines]
        try:
            for chunk in chunk_lines(lines):
                await channel.send(chunk, allowed_mentions=NO_PING)
        except discord.HTTPException as e:
            log.warning("로그 채널 전송 실패: %s", e)

    async def apply_changes(self, changes: list[RoleChange]) -> list[str]:
        """DB에서 바뀐 VIP 상태를 실제 역할에 반영. 실패한 항목을 로그용 문장으로 돌려준다."""
        guild, role = self.guild, self.vip_role()
        if not changes or guild is None:
            return []
        if role is None:
            return ["⚠️ VIP 역할이 설정되지 않아 역할은 바꾸지 못했어요. `/vip설정`에서 VIP 역할을 지정해주세요."]
        errors = []
        for ch in changes:
            member = guild.get_member(ch.user_id)
            if member is None:  # 서버에 없음: 기록만 유지 (다시 들어오면 재부여)
                continue
            try:
                if ch.add and role not in member.roles:
                    await member.add_roles(role, reason=f"VIP {ch.reason}")
                elif not ch.add and role in member.roles:
                    await member.remove_roles(role, reason=f"VIP 회수: {ch.reason}")
            except discord.HTTPException as e:
                errors.append(f"❌ 역할 {'부여' if ch.add else '회수'} 실패 · <@{ch.user_id}> · {e.text or e} "
                              f"(봇 역할이 VIP 역할보다 위에 있고 '역할 관리' 권한이 있어야 해요)")
        return errors

    # ------------------------------------------------------------ 누적 현황 메시지
    def status_embed(self) -> discord.Embed:
        now = self.svc.now()
        rows = self.svc.status_rows()
        lines = []
        for i, r in enumerate(rows[:STATUS_MAX_ROWS], start=1):
            mark = "⚠️ " if r.warn else ""
            lines.append(f"**{i}.** <@{r.user_id}> · {won(r.total)} · {mark}{r.label}")
        if len(rows) > STATUS_MAX_ROWS:
            lines.append(f"… 외 {len(rows) - STATUS_MAX_ROWS}명")
        total = sum(r.total for r in rows)
        e = discord.Embed(
            title=f"{now.year}년 {now.month}월 후원 현황",
            description="\n".join(lines) or "이번 달 후원 기록이 아직 없어요.",
            color=discord.Color.gold(),
        )
        e.set_footer(text=f"이번 달 합계 {won(total)} · VIP 기준 월 {won(self.svc.threshold)} · "
                          f"마지막 갱신 {now.month}/{now.day} {now:%H:%M}")
        return e

    def total_embed(self) -> discord.Embed:
        now = self.svc.now()
        totals = sorted(self.svc.all_time_totals().items(), key=lambda kv: (-kv[1], kv[0]))
        vips = {v.user_id for v in self.svc.vip_members()}
        lines = [f"**{i}.** <@{u}> · {won(t)}" + (" · 👑" if u in vips else "")
                 for i, (u, t) in enumerate(totals[:STATUS_MAX_ROWS], start=1)]
        if len(totals) > STATUS_MAX_ROWS:
            lines.append(f"… 외 {len(totals) - STATUS_MAX_ROWS}명")
        first = self.svc.first_donation_date()
        e = discord.Embed(
            title="전체 누적 후원 현황",
            description="\n".join(lines) or "아직 후원 기록이 없어요.",
            color=discord.Color.dark_gold(),
        )
        since = f"{first:%Y-%m-%d}부터 · " if first else ""
        e.set_footer(text=f"{since}누적 합계 {won(sum(t for _, t in totals))} · 후원자 {len(totals)}명 · "
                          f"👑 현재 VIP · 마지막 갱신 {now.month}/{now.day} {now:%H:%M}")
        return e

    async def _upsert_message(self, channel: discord.TextChannel, key: str, embed: discord.Embed):
        """저장된 메시지를 고치고, 없거나 지워졌으면 새로 올려 ID를 저장한다."""
        message_id = self.svc.int_setting(key)
        try:
            if message_id:
                try:
                    msg = await channel.fetch_message(message_id)
                    await msg.edit(content=None, embed=embed, allowed_mentions=NO_PING)
                    return
                except discord.NotFound:
                    pass  # 메시지가 지워짐 → 새로 올린다
            msg = await channel.send(embed=embed, allowed_mentions=NO_PING)
            self.svc.set_setting(key, msg.id)
        except discord.HTTPException as e:
            log.warning("현황 메시지 갱신 실패 (%s): %s", key, e)

    async def refresh_status(self):
        """월 후원 현황 + 전체 누적 현황 메시지를 갱신. 누적 채널을 따로 정하지 않으면 현황 채널에 함께 둔다."""
        status_channel = self._channel("status_channel_id")
        total_channel = self._channel("total_channel_id") or status_channel
        async with self._status_lock:
            if status_channel is not None:
                await self._upsert_message(status_channel, "status_message_id", self.status_embed())
            if total_channel is not None:
                await self._upsert_message(total_channel, "total_message_id", self.total_embed())

    # ------------------------------------------------------------ 정산
    async def run_settlement(self, y: int, m: int, auto: bool):
        async with self._settle_lock:
            if auto:  # 월이 바뀔 때 지난달 최종 현황을 로그에 남긴다
                totals = sorted(self.svc.month_totals(y, m).items(), key=lambda kv: -kv[1])
                lines = [f"📊 **{y}년 {m}월 최종 후원 현황** (합계 {won(sum(v for _, v in totals))})"]
                lines += [f"{i}. <@{u}> · {won(t)}" for i, (u, t) in enumerate(totals, start=1)] or ["후원 기록 없음"]
                await self.send_log(lines)
            result = self.svc.settle(y, m)
            errors = await self.apply_changes(result.changes)
            until = month_end(*add_months(y, m, 1))
            lines = [f"🧾 **{result.summary()}**{'' if auto else ' (수동 실행)'}"]
            lines += [f"VIP 신규 · <@{u}> · {m}월 실적 · {short_date(until)}까지" for u in result.new]
            lines += [f"VIP 유지 · <@{u}> · {m}월 실적 · {short_date(until)}까지" for u in result.kept]
            lines += [f"VIP 회수 · <@{u}> · {m}월 합계 {won(t)}" for u, t in result.revoked]
            await self.send_log(lines + errors)
        await self.refresh_status()
        return result, errors

    async def catch_up(self):
        for y, m in self.svc.pending_settlements():
            await self.run_settlement(y, m, auto=True)

    @tasks.loop(hours=1)
    async def hourly(self):  # 밀린 정산 확인 + 현황 백업 갱신 (봇 시작 직후에도 한 번 실행)
        await self.catch_up()
        await self.refresh_status()

    @tasks.loop(time=time(hour=0, minute=0, second=10, tzinfo=KST))
    async def midnight(self):  # 매월 1일 0시 정산 + 날짜가 바뀌어 '회수 예정' 표시 갱신
        await self.catch_up()
        await self.refresh_status()

    @hourly.before_loop
    @midnight.before_loop
    async def _wait_ready(self):
        await self.bot.wait_until_ready()

    @hourly.error
    @midnight.error
    async def _loop_error(self, error: Exception):
        log.exception("VIP 예약 작업 오류", exc_info=error)

    # ------------------------------------------------------------ 이벤트
    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if member.guild.id != self.cfg.guild_id:
            return
        v = self.svc.get_vip(member.id)
        if v and v.vip_until >= self.svc.today():
            errors = await self.apply_changes([RoleChange(member.id, True, "서버 재입장", v.vip_until)])
            await self.send_log([f"VIP 재부여 · <@{member.id}> · 서버 재입장 · {short_date(v.vip_until)}까지"] + errors)

    # ------------------------------------------------------------ 명령어
    @app_commands.command(name="후원등록", description="후원 기록을 저장합니다 (운영진)")
    @app_commands.describe(유저="후원자", 금액="후원 금액(원)", 날짜="후원한 날 (예: 2026-12-31, 비우면 오늘)",
                           메모="후원 플랫폼, 이벤트명 등")
    @app_commands.guild_only()
    async def donate(self, interaction: discord.Interaction, 유저: discord.Member,
                     금액: app_commands.Range[int, 1, 100_000_000], 날짜: str | None = None,
                     메모: str | None = None):
        if not await self.check_admin(interaction):
            return
        today = self.svc.today()
        try:
            donated_on = parse_date(날짜, today) if 날짜 else today
        except ValueError:
            return await interaction.response.send_message(
                "❌ 날짜 형식이 올바르지 않아요. 예: 2026-12-31", ephemeral=True)
        if 유저.bot:
            return await interaction.response.send_message("❌ 봇은 후원자로 등록할 수 없어요.", ephemeral=True)
        try:
            r = self.svc.add_donation(유저.id, 금액, donated_on, 메모, interaction.user.id)
        except ValueError as e:
            return await interaction.response.send_message(f"❌ {e}", ephemeral=True)

        d = r.donation
        lines = [f"💰 후원 입력 · <@{d.user_id}> · {won(d.amount)} · {d.donated_on:%Y-%m-%d} · "
                 f"{d.donated_on.month}월 누적 {won(r.month_total)} · 입력 <@{interaction.user.id}>"
                 + (f" · 메모: {d.memo}" if d.memo else "") + f" · 기록 #{d.id}"]
        reply = [f"✅ {유저.mention}님 {won(d.amount)} 기록했어요 ({d.donated_on:%Y-%m-%d}).",
                 f"{d.donated_on.month}월 누적: **{won(r.month_total)}**"]
        if r.early:
            errors = await self.apply_changes([r.early])
            lines.append(f"VIP 부여 · <@{d.user_id}> · 조기 부여 · {short_date(r.early.until)}까지")
            lines += errors
            reply.append(f"🎉 이번 달 누적이 기준을 넘어 **VIP를 바로 줬어요** ({short_date(r.early.until)}까지)")
            reply += errors
        if r.settled_month:
            reply.append(f"⚠️ 이미 정산이 끝난 {d.donated_on.month}월 기록이에요. "
                         f"`/vip정산 월:{d.donated_on:%Y-%m}`으로 다시 정산하면 VIP에 반영돼요.")
        await interaction.response.send_message("\n".join(reply), ephemeral=True)
        await self.send_log(lines)
        await self.refresh_status()

    @app_commands.command(name="vip목록", description="현재 VIP와 다음 정산 때 유지/회수 예정을 봅니다 (운영진)")
    @app_commands.guild_only()
    async def vip_list(self, interaction: discord.Interaction):
        if not await self.check_admin(interaction):
            return
        today = self.svc.today()
        totals = self.svc.month_totals(today.year, today.month)
        vips = sorted(self.svc.vip_members(), key=lambda v: (-totals.get(v.user_id, 0), v.user_id))
        if not vips:
            return await interaction.response.send_message("현재 VIP가 없습니다.", ephemeral=True)
        lines = []
        for i, v in enumerate(vips, start=1):
            total = totals.get(v.user_id, 0)
            nxt = "회수 예정" if self.svc.will_be_revoked(v, total) else "유지"
            lines.append(f"**{i}.** <@{v.user_id}> · {short_date(v.vip_until)}까지 ({v.reason})\n"
                         f"　{today.month}월 누적 {won(total)} · 다음 정산: **{nxt}**")
        await LinePager("👑 VIP 목록", lines, f"총 {len(vips)}명 · 기준 월 {won(self.svc.threshold)}").send(interaction)

    @app_commands.command(name="vip정산", description="정산을 수동으로 실행합니다 (지난달 기록을 고친 뒤 다시 정산) (운영진)")
    @app_commands.describe(월="정산할 달 (예: 2026-12, 비우면 지난달)")
    @app_commands.guild_only()
    async def vip_settle(self, interaction: discord.Interaction, 월: str | None = None):
        if not await self.check_admin(interaction):
            return
        today = self.svc.today()
        try:
            y, m = parse_month(월, today) if 월 else add_months(today.year, today.month, -1)
        except ValueError:
            return await interaction.response.send_message("❌ 월 형식이 올바르지 않아요. 예: 2026-12", ephemeral=True)
        if (y, m) >= (today.year, today.month):
            return await interaction.response.send_message("❌ 아직 끝나지 않은 달은 정산할 수 없어요.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        result, errors = await self.run_settlement(y, m, auto=False)
        await interaction.followup.send("\n".join([f"✅ {y}년 {result.summary()}"] + errors), ephemeral=True)

    @app_commands.command(name="vip수동", description="실적 없이 VIP를 줍니다 (이벤트 보상 등) (운영진)")
    @app_commands.describe(유저="VIP를 줄 유저", 개월="1이면 이번 달 말일까지, 2면 다음 달 말일까지")
    @app_commands.guild_only()
    async def vip_manual(self, interaction: discord.Interaction, 유저: discord.Member,
                         개월: app_commands.Range[int, 1, 12] = 1):
        if not await self.check_admin(interaction):
            return
        ch = self.svc.grant_manual(유저.id, 개월)
        errors = await self.apply_changes([ch])
        await interaction.response.send_message(
            "\n".join([f"✅ {유저.mention}님에게 VIP를 줬어요 ({short_date(ch.until)}까지, 수동)."] + errors), ephemeral=True)
        await self.send_log([f"VIP 부여 · <@{유저.id}> · 수동 (입력 <@{interaction.user.id}>) · "
                             f"{short_date(ch.until)}까지"] + errors)
        await self.refresh_status()

    @app_commands.command(name="vip제거", description="VIP를 즉시 회수합니다 (환불, 제재 등) (운영진)")
    @app_commands.describe(유저="VIP를 회수할 유저")
    @app_commands.guild_only()
    async def vip_remove(self, interaction: discord.Interaction, 유저: discord.Member):
        if not await self.check_admin(interaction):
            return
        removed = self.svc.remove_vip(유저.id)
        role = self.vip_role()
        if removed is None and (role is None or role not in 유저.roles):
            return await interaction.response.send_message(f"{유저.mention}님은 VIP가 아니에요.", ephemeral=True)
        errors = await self.apply_changes([RoleChange(유저.id, False, "제거")])
        await interaction.response.send_message(
            "\n".join([f"✅ {유저.mention}님의 VIP를 회수했어요."] + errors), ephemeral=True)
        await self.send_log([f"VIP 회수 · <@{유저.id}> · 제거 (입력 <@{interaction.user.id}>)"] + errors)
        await self.refresh_status()

    @app_commands.command(name="후원내역", description="유저의 월별 후원 기록을 보고 수정·삭제합니다 (운영진)")
    @app_commands.describe(유저="조회할 유저", 월="조회할 달 (예: 2026-12, 비우면 이번 달)")
    @app_commands.guild_only()
    async def donation_history(self, interaction: discord.Interaction, 유저: discord.Member,
                               월: str | None = None):
        if not await self.check_admin(interaction):
            return
        today = self.svc.today()
        try:
            y, m = parse_month(월, today) if 월 else (today.year, today.month)
        except ValueError:
            return await interaction.response.send_message("❌ 월 형식이 올바르지 않아요. 예: 2026-12", ephemeral=True)
        donations = self.svc.donations_of(유저.id, y, m)
        total = sum(d.amount for d in donations)
        lines = [f"`#{d.id}` {d.donated_on.month}/{d.donated_on.day} · **{won(d.amount)}**"
                 + (f" · {d.memo}" if d.memo else "") + f" · 입력 <@{d.added_by}>" for d in donations]
        e = discord.Embed(title=f"{유저.display_name}님의 {y}년 {m}월 후원 내역",
                          description="\n".join(lines) or "이 달의 후원 기록이 없어요.",
                          color=discord.Color.gold())
        e.set_footer(text=f"합계 {won(total)} · 아래에서 기록을 골라 수정·삭제할 수 있어요" if donations else "")
        if not donations:
            return await interaction.response.send_message(embed=e, ephemeral=True)
        await interaction.response.send_message(embed=e, view=DonationEditor(self, donations[-25:]), ephemeral=True)

    @app_commands.command(name="vip설정", description="VIP 기준과 역할·채널을 설정합니다. 값 없이 실행하면 현재 설정을 봅니다 (운영진)")
    @app_commands.describe(기준금액="VIP 기준 월 후원 금액(원)", 조기부여="이번 달 기준 달성 즉시 VIP를 줄지",
                           vip역할="VIP 역할", 로그채널="처리 결과를 남길 채널 (운영진 전용 권장)",
                           현황채널="월 후원 현황 메시지를 둘 채널",
                           누적채널="전체 누적 현황 메시지를 둘 채널 (비우면 현황 채널에 함께)", 회수예정일수="말일 며칠 전부터 '회수 예정'을 표시할지")
    @app_commands.guild_only()
    async def vip_settings(self, interaction: discord.Interaction,
                           기준금액: app_commands.Range[int, 1000, 100_000_000] | None = None,
                           조기부여: bool | None = None, vip역할: discord.Role | None = None,
                           로그채널: discord.TextChannel | None = None,
                           현황채널: discord.TextChannel | None = None,
                           누적채널: discord.TextChannel | None = None,
                           회수예정일수: app_commands.Range[int, 0, 27] | None = None):
        if not await self.check_admin(interaction):
            return
        changed = []
        if 기준금액 is not None:
            self.svc.set_setting("threshold", 기준금액)
            changed.append(f"기준 금액 → {won(기준금액)}")
        if 조기부여 is not None:
            self.svc.set_setting("early_grant", "1" if 조기부여 else "0")
            changed.append(f"조기 부여 → {'켜짐' if 조기부여 else '꺼짐'}")
        warn = []
        if vip역할 is not None:
            me = interaction.guild.me
            if vip역할.managed or vip역할.is_default():
                return await interaction.response.send_message("❌ 그 역할은 VIP 역할로 쓸 수 없어요.", ephemeral=True)
            if vip역할 >= me.top_role:
                warn.append("⚠️ 봇 역할이 VIP 역할보다 아래에 있어요. 서버 설정 → 역할에서 봇 역할을 VIP 역할 위로 올려주세요.")
            if not me.guild_permissions.manage_roles:
                warn.append("⚠️ 봇에게 '역할 관리' 권한이 없어요. 서버 설정 → 역할에서 봇 역할에 권한을 주세요.")
            self.svc.set_setting("vip_role_id", vip역할.id)
            changed.append(f"VIP 역할 → {vip역할.mention}")
        if 로그채널 is not None:
            self.svc.set_setting("log_channel_id", 로그채널.id)
            changed.append(f"로그 채널 → {로그채널.mention}")
        if 현황채널 is not None:
            self.svc.set_setting("status_channel_id", 현황채널.id)
            self.svc.set_setting("status_message_id", None)  # 새 채널에 새 메시지
            if not self.svc.int_setting("total_channel_id"):
                self.svc.set_setting("total_message_id", None)
            changed.append(f"현황 채널 → {현황채널.mention}")
        if 누적채널 is not None:
            self.svc.set_setting("total_channel_id", 누적채널.id)
            self.svc.set_setting("total_message_id", None)
            changed.append(f"누적 현황 채널 → {누적채널.mention}")
        if 회수예정일수 is not None:
            self.svc.set_setting("warn_days", 회수예정일수)
            changed.append(f"회수 예정 표시 → 말일 {회수예정일수}일 전부터")

        def mention(key, fmt):
            v = self.svc.int_setting(key)
            return fmt.format(v) if v else "설정 안 됨"

        current = [
            f"기준 금액: **{won(self.svc.threshold)}**",
            f"조기 부여: **{'켜짐' if self.svc.early_grant else '꺼짐'}**",
            f"VIP 역할: {mention('vip_role_id', '<@&{}>')}",
            f"로그 채널: {mention('log_channel_id', '<#{}>')}",
            f"현황 채널: {mention('status_channel_id', '<#{}>')}",
            f"누적 현황 채널: {mention('total_channel_id', '<#{}>') if self.svc.int_setting('total_channel_id') else '현황 채널과 같음'}",
            f"회수 예정 표시: 말일 {self.svc.warn_days}일 전부터",
            f"마지막 정산: {self.svc.get_setting('last_settled_month') or '없음'}",
        ]
        e = discord.Embed(title="⚙️ VIP 설정", description="\n".join(current), color=discord.Color.gold())
        if changed:
            e.add_field(name="변경됨", value="\n".join(changed), inline=False)
        if warn:
            e.add_field(name="확인 필요", value="\n".join(warn), inline=False)
        await interaction.response.send_message(embed=e, ephemeral=True)
        if changed:
            await self.send_log([f"⚙️ VIP 설정 변경 (입력 <@{interaction.user.id}>): " + ", ".join(changed)])
            await self.refresh_status()

    @app_commands.command(name="내vip", description="내 VIP 상태와 이번 달 후원 누적을 봅니다")
    @app_commands.guild_only()
    async def my_vip(self, interaction: discord.Interaction):
        today = self.svc.today()
        thr = self.svc.threshold
        total = self.svc.month_total(interaction.user.id, today.year, today.month)
        v = self.svc.get_vip(interaction.user.id)
        e = discord.Embed(title="👑 내 VIP 상태", color=discord.Color.gold())
        e.add_field(name="상태", value=f"VIP ({v.vip_until:%Y-%m-%d}까지)" if v else "VIP 아님", inline=True)
        e.add_field(name=f"{today.month}월 누적", value=won(total), inline=True)
        if total >= thr:
            nxt = "다음 달 VIP 조건을 채웠어요 🎉"
        else:
            nxt = f"다음 달 VIP까지 **{won(thr - total)}** 남았어요"
        e.add_field(name="다음 달", value=nxt, inline=False)
        e.set_footer(text=f"매월 1일, 지난달 후원 합계가 {won(thr)} 이상이면 그 달 말일까지 VIP")
        await interaction.response.send_message(embed=e, ephemeral=True)


# ------------------------------------------------------------------ /후원내역 수정·삭제 UI
class DonationEditor(discord.ui.View):
    def __init__(self, cog: VipCog, donations):
        super().__init__(timeout=600)
        self.cog = cog
        self.by_id = {d.id: d for d in donations}
        self.selected: int | None = None
        self.picker.options = [
            discord.SelectOption(label=f"#{d.id} · {d.donated_on.month}/{d.donated_on.day} · {won(d.amount)}",
                                 description=(d.memo or "")[:100] or None, value=str(d.id))
            for d in donations
        ]

    @discord.ui.select(placeholder="수정하거나 삭제할 기록을 고르세요", min_values=1, max_values=1)
    async def picker(self, interaction: discord.Interaction, select: discord.ui.Select):
        self.selected = int(select.values[0])
        self.edit_button.disabled = False
        self.delete_button.disabled = False
        for opt in select.options:
            opt.default = opt.value == select.values[0]
        await interaction.response.edit_message(view=self)

    @discord.ui.button(label="수정", style=discord.ButtonStyle.primary, disabled=True)
    async def edit_button(self, interaction: discord.Interaction, _):
        d = self.by_id[self.selected]
        await interaction.response.send_modal(EditModal(self.cog, d))

    @discord.ui.button(label="삭제", style=discord.ButtonStyle.danger, disabled=True)
    async def delete_button(self, interaction: discord.Interaction, _):
        svc = self.cog.svc
        try:
            d = svc.delete_donation(self.selected, interaction.user.id)
        except ValueError as e:
            return await interaction.response.send_message(f"❌ {e}", ephemeral=True)
        total = svc.month_total(d.user_id, d.donated_on.year, d.donated_on.month)
        msg = [f"🗑️ 기록 #{d.id} ({d.donated_on:%Y-%m-%d} {won(d.amount)})을 삭제했어요. "
               f"{d.donated_on.month}월 누적 {won(total)}.",
               "VIP 상태는 자동으로 바뀌지 않아요. 환불이면 `/vip제거`로 회수해주세요."]
        if svc.is_settled(d.donated_on.year, d.donated_on.month):
            msg.append(f"지난달 기록이면 `/vip정산 월:{d.donated_on:%Y-%m}`으로 다시 정산하세요.")
        self.by_id.pop(d.id, None)
        self.picker.options = [o for o in self.picker.options if o.value != str(d.id)]
        self.selected = None
        self.edit_button.disabled = self.delete_button.disabled = True
        if not self.picker.options:
            self.picker.disabled = True
            self.picker.options = [discord.SelectOption(label="기록 없음", value="0")]
        await interaction.response.edit_message(view=self)
        await interaction.followup.send("\n".join(msg), ephemeral=True)
        await self.cog.send_log([f"🗑️ 후원 기록 삭제 · #{d.id} · <@{d.user_id}> · {d.donated_on:%Y-%m-%d} · "
                                 f"{won(d.amount)} · 처리 <@{interaction.user.id}>"])
        await self.cog.refresh_status()


class EditModal(discord.ui.Modal, title="후원 기록 수정"):
    def __init__(self, cog: VipCog, d):
        super().__init__()
        self.cog, self.d = cog, d
        self.amount = discord.ui.TextInput(label="금액(원)", default=str(d.amount), max_length=12)
        self.day = discord.ui.TextInput(label="후원 날짜 (YYYY-MM-DD)", default=d.donated_on.isoformat(), max_length=10)
        self.memo = discord.ui.TextInput(label="메모", default=d.memo or "", required=False, max_length=200)
        for item in (self.amount, self.day, self.memo):
            self.add_item(item)

    async def on_submit(self, interaction: discord.Interaction):
        svc = self.cog.svc
        try:
            amount = int(self.amount.value.replace(",", "").replace("원", "").strip())
            day = parse_date(self.day.value, svc.today())
        except ValueError:
            return await interaction.response.send_message(
                "❌ 금액이나 날짜 형식이 올바르지 않아요. 예: 30000, 2026-12-31", ephemeral=True)
        try:
            before, r = svc.edit_donation(self.d.id, amount, day, self.memo.value.strip() or None)
        except ValueError as e:
            return await interaction.response.send_message(f"❌ {e}", ephemeral=True)
        after = r.donation
        msg = [f"✏️ 기록 #{after.id} 수정: {before.donated_on:%Y-%m-%d} {won(before.amount)} → "
               f"{after.donated_on:%Y-%m-%d} {won(after.amount)}",
               f"{after.donated_on.month}월 누적: **{won(r.month_total)}**"]
        log_lines = [f"✏️ 후원 기록 수정 · #{after.id} · <@{after.user_id}> · "
                     f"{before.donated_on:%Y-%m-%d} {won(before.amount)}"
                     + (f" ({before.memo})" if before.memo else "") + " → "
                     f"{after.donated_on:%Y-%m-%d} {won(after.amount)}"
                     + (f" ({after.memo})" if after.memo else "") + f" · 처리 <@{interaction.user.id}>"]
        if r.early:
            errors = await self.cog.apply_changes([r.early])
            msg.append(f"🎉 기준을 넘어 VIP를 줬어요 ({short_date(r.early.until)}까지)")
            log_lines.append(f"VIP 부여 · <@{after.user_id}> · 조기 부여 · {short_date(r.early.until)}까지")
            msg += errors
            log_lines += errors
        settled = {(x.year, x.month) for x in (before.donated_on, after.donated_on) if svc.is_settled(x.year, x.month)}
        for y, m in sorted(settled):
            msg.append(f"⚠️ 정산이 끝난 {m}월 기록이에요. `/vip정산 월:{y}-{m:02d}`으로 다시 정산하세요.")
        await interaction.response.send_message("\n".join(msg), ephemeral=True)
        await self.cog.send_log(log_lines)
        await self.cog.refresh_status()
