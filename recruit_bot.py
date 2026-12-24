import json
import os
import re
from pathlib import Path

import aiohttp
import discord
from discord import app_commands

TOKEN = os.getenv("DISCORD_TOKEN") or "ضع_التوكن_هنا"
CONFIG = Path(__file__).with_name("config.json")
LEGIONS = {"1": "الفيلق الأول", "2": "الفيلق الثاني"}
handled = set()  # يمنع معالجة نفس الطلب مرتين
API = "https://api2.warera.io/trpc/"
API_KEY = os.getenv("WARERA_API_KEY")  # اختياري


async def warera(session, endpoint, payload):
    headers = {"X-API-Key": API_KEY} if API_KEY else {}
    async with session.get(API + endpoint, params={"input": json.dumps(payload)},
                           headers=headers) as r:
        r.raise_for_status()
        return (await r.json())["result"]["data"]


async def find_player(username):
    """يرجع بيانات اللاعب إذا الاسم مطابق تماماً، وإلا None"""
    wanted = username.strip().casefold()
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as session:
        found = await warera(session, "search.searchAnything", {"searchText": username.strip()})
        # البحث تقريبي، لذلك نطابق الاسم بنفسنا
        for user_id in found["userIds"][:10]:
            user = await warera(session, "user.getUserLite", {"userId": user_id})
            if user["username"].casefold() == wanted:
                return user
    return None


def load():
    return json.loads(CONFIG.read_text("utf-8")) if CONFIG.exists() else {}


def save(data):
    CONFIG.write_text(json.dumps(data), "utf-8")


class ApplyModal(discord.ui.Modal):
    name = discord.ui.TextInput(label="اسمك داخل اللعبة", max_length=50)
    level = discord.ui.TextInput(label="مستواك (اللفل)", max_length=20)
    notes = discord.ui.TextInput(label="ملاحظات", style=discord.TextStyle.paragraph,
                                 required=False, max_length=500)

    def __init__(self, legion):
        super().__init__(title=f"التقديم على {LEGIONS[legion]}")
        self.legion = legion

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True)
        cfg = load().get(str(interaction.guild_id))
        channel = interaction.guild.get_channel(cfg["channel"]) if cfg else None
        if channel is None:
            await interaction.followup.send("البوت غير مُعد بعد، راجع الإدارة.", ephemeral=True)
            return

        game_name, check = self.name.value.strip(), "✅ الاسم موجود باللعبة"
        try:
            player = await find_player(game_name)
        except Exception as e:  # تعطل الـ API لا يوقف التقديم
            print("WarEra API error:", repr(e))
            check = "⚠️ تعذر التحقق، افحصه يدوياً"
        else:
            if player is None:
                await interaction.followup.send(
                    "ما لكيت هذا الاسم في War Era، تأكد منه وقدم مرة ثانية.", ephemeral=True)
                return
            game_name = player["username"]

        embed = discord.Embed(title="طلب انضمام جديد", color=discord.Color.gold())
        embed.add_field(name="المقدم", value=interaction.user.mention, inline=False)
        embed.add_field(name="الفيلق", value=LEGIONS[self.legion])
        embed.add_field(name="الاسم باللعبة", value=game_name)
        embed.add_field(name="التحقق", value=check)
        embed.add_field(name="المستوى", value=self.level.value)
        embed.add_field(name="ملاحظات", value=self.notes.value or "لا يوجد", inline=False)

        view = discord.ui.View(timeout=None)
        view.add_item(Decision("accept", self.legion, interaction.user.id))
        view.add_item(Decision("reject", self.legion, interaction.user.id))
        try:
            await channel.send(embed=embed, view=view)
        except discord.Forbidden:
            await interaction.followup.send("ما عندي صلاحية أرسل بقناة الطلبات.", ephemeral=True)
            return
        await interaction.followup.send("تم إرسال طلبك، انتظر الرد.", ephemeral=True)


class Decision(discord.ui.DynamicItem[discord.ui.Button],
               template=r"dec:(?P<action>accept|reject):(?P<legion>[12]):(?P<user>\d+)"):
    """أزرار القبول والرفض، تبقى تعمل حتى بعد إعادة تشغيل البوت"""

    def __init__(self, action, legion, user_id):
        accept = action == "accept"
        super().__init__(discord.ui.Button(
            label="قبول" if accept else "رفض",
            style=discord.ButtonStyle.success if accept else discord.ButtonStyle.danger,
            custom_id=f"dec:{action}:{legion}:{user_id}"))
        self.action, self.legion, self.user_id = action, legion, user_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["action"], match["legion"], int(match["user"]))

    async def callback(self, interaction: discord.Interaction):
        cfg = load().get(str(interaction.guild_id), {})
        is_reviewer = any(r.id == cfg.get("reviewer") for r in interaction.user.roles)
        if not (interaction.user.guild_permissions.manage_guild or is_reviewer):
            await interaction.response.send_message("ما عندك صلاحية.", ephemeral=True)
            return
        if interaction.message.id in handled:
            await interaction.response.send_message("هذا الطلب تمت معالجته.", ephemeral=True)
            return
        handled.add(interaction.message.id)
        await interaction.response.defer()

        accepted = self.action == "accept"
        warning = None
        try:
            member = await interaction.guild.fetch_member(self.user_id)
        except discord.NotFound:
            member = None
            warning = "العضو غادر السيرفر."

        if member and accepted:
            role = interaction.guild.get_role(cfg.get(f"role{self.legion}", 0))
            try:
                if role:
                    await member.add_roles(role)
                else:
                    warning = "رتبة الفيلق غير موجودة."
            except discord.Forbidden:
                warning = "ما كدرت أعطي الرتبة: ارفع رتبة البوت فوق رتب الفيالق."

        if member:
            result = "تم قبولك ✅" if accepted else "تم رفض طلبك ❌"
            try:
                await member.send(f"{result} - {LEGIONS[self.legion]}")
            except discord.Forbidden:
                pass  # الخاص مغلق

        embed = interaction.message.embeds[0]
        embed.color = discord.Color.green() if accepted else discord.Color.red()
        embed.set_footer(text=f"{'قبله' if accepted else 'رفضه'}: {interaction.user.display_name}")
        await interaction.edit_original_response(embed=embed, view=None)
        if warning:
            await interaction.followup.send(warning, ephemeral=True)


class Panel(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="الفيلق الأول", style=discord.ButtonStyle.primary, custom_id="apply:1")
    async def first(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ApplyModal("1"))

    @discord.ui.button(label="الفيلق الثاني", style=discord.ButtonStyle.secondary, custom_id="apply:2")
    async def second(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ApplyModal("2"))


class Bot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        self.add_view(Panel())
        self.add_dynamic_items(Decision)
        await self.tree.sync()


bot = Bot()


@bot.tree.command(name="setup", description="تحديد قناة الطلبات ورتب الفيالق")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def setup(interaction: discord.Interaction, review_channel: discord.TextChannel,
                legion1_role: discord.Role, legion2_role: discord.Role,
                reviewer_role: discord.Role = None):
    data = load()
    data[str(interaction.guild_id)] = {
        "channel": review_channel.id, "role1": legion1_role.id, "role2": legion2_role.id,
        "reviewer": reviewer_role.id if reviewer_role else None}
    save(data)
    await interaction.response.send_message("تم الحفظ.", ephemeral=True)


@bot.tree.command(name="panel", description="نشر رسالة التقديم بهذه القناة")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def panel(interaction: discord.Interaction):
    embed = discord.Embed(title="التجنيد مفتوح ⚔️", description="اختر الفيلق الذي تريد التقديم عليه.")
    await interaction.channel.send(embed=embed, view=Panel())
    await interaction.response.send_message("تم النشر.", ephemeral=True)


bot.run(TOKEN)
