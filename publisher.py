"""3-agent: guruhga joylash va jadvallarni yangilab turish.

Asosiy usul — Telegram'ning "boy" (rich) xabarlari: rasm slayd-shousi + jadval + tugmalar,
xuddi guruhdagi hozirgi postlar kabi. Agar ular ishlamasa — zaxira usul:
rasmlar albomi + jadval rasmi."""
import asyncio
import html
import re
import logging

import config
import images
from store import store, now
from tg import bot, TelegramError

log = logging.getLogger("publisher")

_locks: dict[str, asyncio.Lock] = {}
_pending: dict[str, asyncio.Task] = {}
error_hook = None  # checker.report_error


class NotConfigured(Exception):
    pass


def esc(t) -> str:
    return html.escape(str(t or ""), quote=True)


def _lock(key) -> asyncio.Lock:
    if key not in _locks:
        _locks[key] = asyncio.Lock()
    return _locks[key]


def _target(section_key):
    st = store.settings
    gid = st.get("group_id")
    thread = st["topics"].get(section_key)
    if not gid or not thread:
        name = config.TOPIC_KEYS.get(section_key, section_key)
        raise NotConfigured(f"«{name}» bo'limi hali sozlanmagan. Guruhda o'sha bo'limga /bolim {section_key} deb yozing.")
    return gid, thread


def item_state(obj) -> str:
    t = now()
    if not obj.get("in_stock", True):
        return "qolmadi"
    if obj.get("new_until", 0) > t:
        return "new"
    if obj.get("keldi_until", 0) > t:
        return "keldi"
    return ""


def catalog_url(design_id=None) -> str:
    """Jadval tagidagi «📒 Katalog» havolasi — aynan shu dizaynni ochadi.
    BotFather'da Mini App yoqilgan bo'lsa Telegram ichida, aks holda brauzerda ochiladi."""
    if bot.me.get("has_main_web_app") or not config.PUBLIC_URL:
        u = f"https://t.me/{bot.username}?startapp"
        return u + (f"=d_{design_id}" if design_id else "")
    return f"{config.PUBLIC_URL}/app" + (f"?d={design_id}" if design_id else "")


def public_links() -> bool:
    """Guruh postlari ostida «📒 Katalog» tugmalari bo'ladimi. Egasi so'rovi bilan — standart holatda YO'Q
    (sozlama: settings["catalog_buttons"] = True qilinsa qaytadi)."""
    return bool(bot.username) and bool(store.settings.get("catalog_buttons", False))


def keyboard(d) -> dict | None:
    rows = []
    agents = []
    for a in d.get("agents", []):
        user = store.settings["agents"].get(a)
        if user:
            agents.append({"text": a, "url": f"https://t.me/{user}"})
    if agents:
        rows.append(agents)
    if public_links():
        label = "📒 Katalog" if config.LENONUZ else f"📒 {d['title']} — katalogda ochish"
        rows.append([{"text": label, "url": catalog_url(d["id"])}])
    return {"inline_keyboard": rows} if rows else None


# ---------------- HTML quruvchilar ----------------
def _slideshow(d, caption) -> tuple[str, list]:
    media = []
    if not d.get("photos"):
        return "", media
    imgs = ""
    for i, fid in enumerate(d["photos"][:20]):
        mid = f"p{i}"
        media.append({"id": mid, "media": {"type": "photo", "media": fid}})
        imgs += f'<img src="tg://photo?id={mid}"/>'
    tag = "tg-slideshow" if len(media) > 1 else "figure"
    return f"<{tag}>{imgs}<figcaption>{esc(caption)}</figcaption></{tag}>", media


def item_url(d, it) -> str:
    """Jadvaldagi mahsulot nomi havolasi — mahsulot rasmini yengil sahifada tez ochadi."""
    if config.PUBLIC_URL:
        return f"{config.PUBLIC_URL}/p/{d['id']}/{it['id']}"
    if bot.me.get("has_main_web_app"):
        return f"https://t.me/{bot.username}?startapp=i_{d['id']}_{it['id']}"
    return f"{config.PUBLIC_URL}/app?d={d['id']}&i={it['id']}"


def _links_on() -> bool:
    return bool(bot.username) and store.settings.get("item_links", True) and not config.LENONUZ


def _name_cell(it, d=None) -> str:
    s = item_state(it)
    n = esc(it["name"])
    if d is not None and _links_on():
        n = f'<a href="{esc(item_url(d, it))}">{n}</a>'

    if s == "qolmadi":
        if config.LENONUZ:
            return f"❌ <s>{n}</s>"
        return f"<s>{n}</s> ❌ <b>Qolmadi</b>"
    if s == "new":
        return f"{n} 🆕"
    if s == "keldi":
        return f"{n} ✅ <b>Keldi</b>"
    return n


def design_html(d) -> tuple[str, list]:
    if config.LENONUZ:
        import naborlar
        if naborlar.is_whole(d):
            return nabor_post_html(d)
    parts = []
    show, media = _slideshow(d, d["title"])
    if show:
        parts.append(show)
    whole = False
    if config.LENONUZ:
        import naborlar
        whole = naborlar.is_whole(d)
        sec = store.section(d["section"]) or {}
        tags = " ".join(t for t in (_tag(sec.get("title", "")), _code_tag(d)) if t)
        parts.append(f"<blockquote><i>{esc(d['title'])}</i></blockquote>")
        if tags:
            parts.append(f"<p>{tags}</p>")
        if whole and not d.get("in_stock", True):
            parts.append("<p>❌ <b>Bu nabor hozir qolmadi</b></p>")
        if whole and d.get("note"):
            parts.append(f"<p>{esc(naborlar.note_line(d['note']))}</p>")
    else:
        parts.append(f"<blockquote><i>{esc(d['title'])}</i></blockquote>")
    if item_state(d) == "new":
        if not config.LENONUZ:
            parts.append("<p>🆕 <b>Yangi dizayn!</b></p>")
    has_code = any(it.get("code") for c in d["categories"] for it in c["items"])
    has_qty = any(it.get("qty") for c in d["categories"] for it in c["items"])
    has_price = any(it.get("price") for c in d["categories"] for it in c["items"])
    has_total = any(it.get("total") for c in d["categories"] for it in c["items"])
    has_pack = any(it.get("pack") for c in d["categories"] for it in c["items"])
    ncol = 2 + has_code + has_qty + has_pack + has_price + has_total
    rows = ["<tr><th>No.</th><th>Nomi</th>" + ("<th>Kodi</th>" if has_code else "") + ("<th>Soni</th>" if has_qty else "")
            + ("<th>Pochka</th>" if has_pack else "")
            + ("<th>Narxi</th>" if has_price else "") + ("<th>Jami</th>" if has_total else "") + "</tr>"]
    no = 0
    for c in d["categories"]:
        if c["name"] and c["name"] != "Asosiy" and not (config.LENONUZ and c["name"] == "Aralash"):
            rows.append(f'<tr><th colspan="{ncol}" align="center">{esc(c["name"])}</th></tr>')
        for it in c["items"]:
            no += 1
            code = f"<td>{esc(it['code'])}</td>" if has_code else ""
            qv = it.get('qty', '')
            if config.LENONUZ and qv:
                import ops as _ops
                qv = _ops.box(qv)
            qty = f"<td>{esc(qv)}</td>" if has_qty else ""
            qty += f"<td>{esc(it.get('pack', ''))}</td>" if has_pack else ""
            price = f"<td>{esc(it['price'])}</td>" if has_price else ""
            total = f"<td>{esc(it.get('total', ''))}</td>" if has_total else ""
            rows.append(f'<tr><td align="center">{no}</td><td>{_name_cell(it, d)}</td>{code}{qty}{price}{total}</tr>')
    parts.append("<table bordered striped compact>" + "".join(rows) + "</table>")
    if d.get("note") and not whole:
        parts.append(f"<p><b>{esc(d['note'])}</b></p>")
    return "".join(parts), media


def _tag(text) -> str:
    """«Nabor 46» -> #Nabor46, «Pela + choynak to'plami» -> #Pela_choynak_toplami."""
    words = re.findall(r"[0-9A-Za-zА-Яа-яЁёʻʼ']+", text or "")
    words = [w.replace("'", "").replace("ʻ", "").replace("ʼ", "") for w in words]
    if not words:
        return ""
    if len(words) == 2 and words[1].isdigit():
        return "#" + words[0] + words[1]
    return "#" + "_".join(w for w in words if w)


def _code_tag(d) -> str:
    m = re.search(r"kodi\s*[:;]\s*([\w\-]+)", d.get("note") or "", re.I)
    code = m.group(1) if m else d["title"].split("·")[-1].strip()
    if not code or " " in code or len(code) > 14 or not re.search(r"\d", code):
        return ""
    return "#" + re.sub(r"[^0-9A-Za-z]", "_", code)


def _note_pretty(note) -> str:
    icons = {"jami": "📦", "narxi": "💰", "kodi": "🔖"}
    out = []
    for line in (note or "").splitlines():
        k, _, v = line.partition(":")
        if v.strip():
            out.append(f"{icons.get(k.strip().lower(), '•')} {esc(k.strip())}: <b>{esc(v.strip())}</b>")
        elif line.strip():
            out.append(esc(line.strip()))
    return " · ".join(out)


def nabor_post_html(d) -> tuple[str, list]:
    """LENON_UZ: nabor = 1 yaxlit mahsulot — 1 rasm, narxi, jami, ichidagilar ro'yxati (jadvalsiz)."""
    import naborlar
    one = dict(d, photos=(d.get("photos") or [])[:1])
    parts = []
    show, media = _slideshow(one, d["title"])
    if show:
        parts.append(show)
    parts.append(f"<blockquote><i>{esc(d['title'])}</i></blockquote>")
    sec = store.section(d["section"]) or {}
    tags = " ".join(t for t in (_tag(sec.get("title", "")), _code_tag(d)) if t)
    if tags:
        parts.append(f"<p>{tags}</p>")
    if not d.get("in_stock", True):
        parts.append("<p>❌ <b>Bu nabor hozir qolmadi</b></p>")
    f = naborlar.fields(d.get("note"))
    info = []
    if f.get("narxi"):
        info.append(f"💰 Narxi: <b>{esc(f['narxi'])}</b>")
    if f.get("jami"):
        info.append(f"📦 Jami: <b>{esc(f['jami'])}</b>")
    if f.get("kodi"):
        info.append(f"🔖 Kodi: <b>{esc(f['kodi'])}</b>")
    if info:
        parts.append("<p>" + " · ".join(info) + "</p>")
    lines = [f"• {esc(n)}" + (f" — {esc(q)}" if q else "") for n, q in naborlar.contents(d)]
    if lines:
        parts.append("<p><b>Ichida:</b><br>" + "<br>".join(lines) + "</p>")
    return "".join(parts), media


def nabor_html(d) -> tuple[str, list]:
    tpl = store.s["nabor_templates"].get(d["section"]) or {}
    parts = []
    show, media = _slideshow(d, d["title"])
    if show:
        parts.append(show)
    parts.append("<p>꧁👑 <b>LENON</b> 👑꧂</p>")
    s = item_state(d)
    if s == "qolmadi":
        parts.append("<h3>❌ QOLMADI</h3>")
    elif s == "new":
        parts.append("<h3>🆕 YANGI</h3>")
    elif s == "keldi":
        parts.append("<h3>✅ YANA KELDI</h3>")
    parts.append(f"<p><b>Nabor:</b> {esc(d['title'])}<br><b>Jami:</b> {esc(tpl.get('pieces', ''))}ta<br>"
                 f"<b>Narxi:</b> {esc(tpl.get('price', ''))}</p>")
    if tpl.get("items"):
        rows = "".join(f"<tr><td>{esc(n)}</td><td align=\"right\">{esc(q)}</td></tr>" for n, q in tpl["items"])
        parts.append(f"<table bordered striped compact>{rows}</table>")
    return "".join(parts), media


def index_html(section_key) -> str:
    sec = store.section(section_key)
    ds = store.designs_in(section_key)
    lines = []
    for d in ds:
        s = item_state(d)
        mark = {"qolmadi": "❌", "new": "🆕", "keldi": "✅"}.get(s, "▫️")
        link = store.post_link(d)
        name = f'<a href="{esc(link)}">{esc(d["title"])}</a>' if link and s != "qolmadi" else esc(d["title"])
        lines.append(f"{mark} {name}")
    head = f"📋 <b>{esc(sec['title'])} — barcha jadvallar</b>"
    return (f"<p>{head}</p><p>" + "<br>".join(lines) + "</p>"
            "<p><i>Kerakli nomni bosing — o'sha jadval ochiladi. ❌ qolmagan · 🆕 yangi · ✅ yana keldi</i></p>")


# ---------------- zaxira (oddiy) ko'rinish ----------------
def design_table_rows(d):
    rows = []
    no = 0
    for c in d["categories"]:
        if c["name"] and c["name"] != "Asosiy":
            rows.append(("cat", c["name"]))
        for it in c["items"]:
            no += 1
            rows.append(("item", no, it["name"], it.get("code", ""), it["price"], item_state(it)))
    return rows


def nabor_caption(d) -> str:
    tpl = store.s["nabor_templates"].get(d["section"]) or {}
    s = item_state(d)
    head = {"qolmadi": "❌ <b>QOLMADI</b>\n", "new": "🆕 <b>YANGI</b>\n", "keldi": "✅ <b>YANA KELDI</b>\n"}.get(s, "")
    lines = "\n".join(f"{esc(n)} — {esc(q)}" for n, q in tpl.get("items", []))
    return (f"꧁👑 <b>LENON</b> 👑꧂\n{head}\n<b>Nabor:</b> {esc(d['title'])}\n<b>Jami:</b> {esc(tpl.get('pieces',''))}ta\n"
            f"<b>Narxi:</b> {esc(tpl.get('price',''))}\n\n{lines}")


def index_text(section_key) -> str:
    sec = store.section(section_key)
    out = []
    for d in store.designs_in(section_key):
        s = item_state(d)
        mark = {"qolmadi": "❌", "new": "🆕", "keldi": "✅"}.get(s, "▫️")
        link = store.post_link(d)
        out.append(f'{mark} <a href="{esc(link)}">{esc(d["title"])}</a>' if link else f"{mark} {esc(d['title'])}")
    return (f"📋 <b>{esc(sec['title'])} — barcha jadvallar</b>\n\n" + "\n".join(out)
            + "\n\n<i>Kerakli nomni bosing — o'sha jadval ochiladi. ❌ qolmagan · 🆕 yangi · ✅ yana keldi</i>")


# ---------------- yuborish / tahrirlash ----------------
def _rich_allowed() -> bool:
    return config.RICH_MODE != "off" and store.settings.get("rich_ok") is not False


def _links_rejected(e) -> bool:
    desc = str(getattr(e, "description", e)).lower()
    return store.settings.get("item_links", True) and any(
        w in desc for w in ("parse", "tag", "href", "url", "entity", "unsupported", "can't find end"))


def _strip_links(html_text: str) -> str:
    import re
    return re.sub(r'<a href="[^"]*">(.*?)</a>', r"\1", html_text)


async def _send_rich(chat_id, thread, html_text, media, markup):
    try:
        return await _send_rich0(chat_id, thread, html_text, media, markup)
    except TelegramError as e:
        if "<a href" in html_text and _links_rejected(e):
            store.settings["item_links"] = False
            store.save()
            log.warning("Jadvaldagi havolalar qabul qilinmadi, havolasiz yuboriladi: %s", e)
            return await _send_rich0(chat_id, thread, _strip_links(html_text), media, markup)
        raise


async def _edit_rich(chat_id, message_id, html_text, media, markup):
    try:
        return await _edit_rich0(chat_id, message_id, html_text, media, markup)
    except TelegramError as e:
        if "<a href" in html_text and _links_rejected(e):
            store.settings["item_links"] = False
            store.save()
            log.warning("Jadvaldagi havolalar qabul qilinmadi, havolasiz tahrirlanadi: %s", e)
            return await _edit_rich0(chat_id, message_id, _strip_links(html_text), media, markup)
        raise


async def _send_rich0(chat_id, thread, html_text, media, markup):
    rm = {"html": html_text}
    if media:
        rm["media"] = media
    return await bot.call("sendRichMessage", chat_id=chat_id, message_thread_id=thread,
                          rich_message=rm, reply_markup=markup)


async def _edit_rich0(chat_id, message_id, html_text, media, markup):
    rm = {"html": html_text}
    if media:
        rm["media"] = media
    return await bot.call("editMessageText", chat_id=chat_id, message_id=message_id,
                          rich_message=rm, reply_markup=markup)


def _note_rich_failure(e: TelegramError):
    desc = e.description.lower()
    if e.code == 404 or "method not found" in desc or "unknown method" in desc:
        store.settings["rich_ok"] = False
        store.save()


async def _report(context, e):
    log.error("%s: %s", context, e)
    if error_hook:
        await error_hook(context, e)


async def _delete_post(d):
    m = d.get("msg")
    if not m:
        return
    await bot.safe_delete(m["chat_id"], m["message_id"])
    for mid in m.get("extra_ids", []):
        await bot.safe_delete(m["chat_id"], mid)
    d["msg"] = None
    pm = d.pop("pdf_msg", None)
    if pm:
        await bot.safe_delete(pm["chat_id"], pm["message_id"])


async def publish(design_id: str, repost: bool = False):
    """Dizaynni guruhga joylaydi (yoki mavjud postni yangilaydi)."""
    if config.ROTATION:
        # LENON_UZ: guruhga faqat avto-aylantirish orqali chiqadi; qadalgan postlar esa joyida yangilanadi
        d = store.designs.get(design_id)
        if d and d.get("pinned") and d.get("msg") and not d.get("deleted"):
            async with _lock(design_id):
                await _update(d, "design")
        return
    d = store.designs.get(design_id)
    if not d:
        return
    async with _lock(design_id):
        if d.get("deleted"):
            await _delete_post(d)
            store.save()
            return
        gid, thread = _target(d["section"])
        if repost:
            await _delete_post(d)
        kind = store.section(d["section"])["kind"]
        updated = False
        if d.get("msg"):
            updated = await _update(d, kind)
            if not updated:
                await _delete_post(d)
        if not updated:
            await _post_new(d, kind, gid, thread)
            # jadval tagiga — shu jadvalning PDF katalogi (alohida fayl bo'lib)
            if kind == "design":
                try:
                    await _post_pdf(d, gid, thread)
                except Exception as e:  # noqa
                    await _report(f"{d['title']}: PDF jadval tagiga joylanmadi", e)
        store.save()
    if updated:
        if kind == "design":
            queue_pdf(design_id)
        return
    if kind in ("design", "nabor"):
        queue_index(d["section"])


# ---------------- aylantirish: dizaynning yangi nusxasini guruhga yuborish ----------------
async def send_copy(design_id) -> list:
    """Dizaynni guruhga yangi post qilib yuboradi (rasm + jadval + tugmalar). Doimiy post sifatida saqlanmaydi."""
    d = store.designs[design_id]
    gid = store.settings.get("group_id")
    if not gid:
        raise NotConfigured("Guruh ulanmagan")
    tmp = dict(d)
    tmp["msg"] = None
    await _post_new(tmp, "design", gid, -1)
    m = tmp.get("msg") or {}
    ids = [x for x in [m.get("message_id")] + list(m.get("extra_ids") or []) if x]
    pid = await _rasmlar_pdf(d, gid, m.get("message_id"))
    return ids + ([pid] if pid else [])


def _has_item_photos(d) -> bool:
    return any(it.get("photo") for c in d.get("categories", []) for it in c["items"])


async def _rasmlar_pdf(d, chat_id, reply_to=None):
    """Post tagiga «Rasmlar» PDF fayli: har bir mahsulot rasmi bilan (mahsulotlarda rasm bo'lsa)."""
    if not config.LENONUZ or not _has_item_photos(d):
        return None
    # faqat tanlangan bo'limlarda (hozircha — Melamin)
    if d.get("section") not in (store.settings.get("rasmlar_pdf_sections") or ["melamin"]):
        return None
    import webapi
    try:
        pdf, _ = await webapi.cached_pdf(d["id"])
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in d["title"].replace("LENON ", ""))
        reply = {"message_id": reply_to, "allow_sending_without_reply": True} if reply_to else None
        m = await bot.call("sendDocument", files={"document": (f"Rasmlar_{safe}.pdf", pdf, "application/pdf")},
                           chat_id=str(chat_id), caption=f"🖼 Rasmlar — {d['title']}", disable_notification="true",
                           **({"reply_parameters": reply} if reply else {}))
        return m["message_id"]
    except Exception as e:  # noqa
        await _report(f"{d['title']}: «Rasmlar» PDF yuborilmadi", e)
        return None


async def send_preview(design_id, chat_id):
    """Guruhga chiqadigan postni avval adminning o'z chatiga yuboradi (ko'rib chiqish uchun)."""
    tmp = dict(store.designs[design_id])
    tmp["msg"] = None
    await _post_new(tmp, "design", chat_id, -1)
    await _rasmlar_pdf(store.designs[design_id], chat_id, (tmp.get("msg") or {}).get("message_id"))


# ---------------- jadval tagidagi PDF fayl ----------------
async def _post_pdf(d, gid, thread):
    import webapi
    pdf, name = await webapi.cached_pdf(d["id"])
    reply = {"message_id": d["msg"]["message_id"], "allow_sending_without_reply": True} if d.get("msg") else None
    m = await bot.call("sendDocument", files={"document": (name, pdf, "application/pdf")},
                       chat_id=str(gid), message_thread_id=str(thread),
                       caption=f"📄 {d['title']} — PDF katalog", disable_notification="true",
                       **({"reply_parameters": reply} if reply else {}))
    d["pdf_msg"] = {"chat_id": gid, "message_id": m["message_id"], "sig": webapi._pdf_sig(d)}


async def refresh_pdf(design_id):
    """Jadval o'zgargach — tagidagi PDF faylni o'sha joyida yangilaydi (yangi xabar yubormaydi)."""
    if config.ROTATION:
        return
    import webapi
    d = store.designs.get(design_id)
    if not d or d.get("deleted") or not d.get("msg"):
        return
    pm = d.get("pdf_msg")
    sig = webapi._pdf_sig(d)
    if pm and pm.get("sig") == sig:
        return
    pdf, name = await webapi.cached_pdf(design_id)
    if pm:
        try:
            await bot.call("editMessageMedia", files={"doc": (name, pdf, "application/pdf")},
                           chat_id=str(pm["chat_id"]), message_id=str(pm["message_id"]),
                           media={"type": "document", "media": "attach://doc",
                                  "caption": f"📄 {d['title']} — PDF katalog"})
            pm["sig"] = sig
            store.save()
            return
        except TelegramError as e:
            if "not modified" in e.description:
                pm["sig"] = sig
                return
            await bot.safe_delete(pm["chat_id"], pm["message_id"])
    gid, thread = _target(d["section"])
    await _post_pdf(d, gid, thread)
    store.save()


async def ensure_pdfs(notify_uid=None):
    """Guruhdagi har bir jadval tagida PDF borligini tekshiradi; yo'q yoki eskirgan bo'lsa — joylaydi/yangilaydi.
    To'xtab qolgan ish (masalan server qayta ishga tushgani) shu bilan oxirigacha yetkaziladi."""
    if REBUILD["on"] or config.ROTATION:
        return
    todo = [d["id"] for d in store.designs.values()
            if d.get("msg") and not d.get("deleted") and store.section(d["section"])["kind"] == "design"]
    done = 0
    for did in todo:
        try:
            before = (store.designs[did].get("pdf_msg") or {}).get("sig")
            await refresh_pdf(did)
            if (store.designs[did].get("pdf_msg") or {}).get("sig") != before:
                done += 1
                await asyncio.sleep(3)
        except NotConfigured:
            return
        except Exception as e:  # noqa
            await _report(f"{store.designs[did]['title']}: PDF joylanmadi", e)
    if notify_uid and done:
        await bot.send(notify_uid, f"📄 {done} ta jadval tagiga PDF katalog joylandi/yangilandi.")


_pdf_tasks: dict = {}


def queue_pdf(design_id, delay=60):
    t = _pdf_tasks.get(design_id)
    if t and not t.done():
        t.cancel()

    async def later():
        try:
            await asyncio.sleep(delay)
            while REBUILD["on"]:
                await asyncio.sleep(10)
            await refresh_pdf(design_id)
        except asyncio.CancelledError:
            pass
        except Exception as e:  # noqa
            await _report("PDF yangilanmadi", e)
    _pdf_tasks[design_id] = asyncio.get_event_loop().create_task(later())


async def _post_new(d, kind, gid, thread):
    markup = keyboard(d) if kind == "design" else (
        {"inline_keyboard": [[{"text": "📒 Katalog", "url": catalog_url(d["id"])}]]} if public_links() else None)
    if kind == "photos":
        if not d.get("photos"):
            return
        m = await bot.call("sendPhoto", chat_id=gid, message_thread_id=thread, photo=d["photos"][0],
                           caption=esc(d.get("note") or d["title"]), parse_mode="HTML")
        d["msg"] = {"chat_id": gid, "message_id": m["message_id"], "mode": "photo", "extra_ids": []}
        return

    if _rich_allowed():
        html_text, media = design_html(d) if kind == "design" else nabor_html(d)
        try:
            m = await _send_rich(gid, thread, html_text, media, markup)
            d["msg"] = {"chat_id": gid, "message_id": m["message_id"], "mode": "rich", "extra_ids": []}
            if store.settings.get("rich_ok") is None:
                store.settings["rich_ok"] = True
            return
        except TelegramError as e:
            _note_rich_failure(e)
            await _report(f"{d['title']}: boy xabar yuborilmadi, oddiy usulga o'tildi", e)

    # zaxira usuli
    extra = []
    if kind == "design":
        if len(d["photos"]) > 1:
            album = [{"type": "photo", "media": f} for f in d["photos"][:10]]
            album[0]["caption"] = d["title"]
            ms = await bot.call("sendMediaGroup", chat_id=gid, message_thread_id=thread, media=album)
            extra = [x["message_id"] for x in ms]
        elif d["photos"]:
            ms = await bot.call("sendPhoto", chat_id=gid, message_thread_id=thread, photo=d["photos"][0],
                                caption=d["title"])
            extra = [ms["message_id"]]
        png = images.render_table(d["title"], design_table_rows(d), d.get("note", ""))
        m = await bot.call("sendPhoto", files={"photo": ("jadval.jpg", png, "image/jpeg")},
                           chat_id=str(gid), message_thread_id=str(thread), caption=d["title"],
                           reply_markup=markup)
    else:  # nabor
        if d.get("photos"):
            m = await bot.call("sendPhoto", chat_id=gid, message_thread_id=thread, photo=d["photos"][0],
                               caption=nabor_caption(d), parse_mode="HTML", reply_markup=markup)
        else:
            m = await bot.send(gid, nabor_caption(d), message_thread_id=thread, reply_markup=markup)
    d["msg"] = {"chat_id": gid, "message_id": m["message_id"], "mode": "fallback", "extra_ids": extra}


async def _update(d, kind) -> bool:
    """Mavjud postni tahrirlaydi. Muvaffaqiyatli bo'lsa True."""
    m = d["msg"]
    markup = keyboard(d) if kind == "design" else (
        {"inline_keyboard": [[{"text": "📒 Katalog", "url": catalog_url(d["id"])}]]} if public_links() else None)
    try:
        if kind == "photos":
            await bot.call("editMessageCaption", chat_id=m["chat_id"], message_id=m["message_id"],
                           caption=esc(d.get("note") or d["title"]), parse_mode="HTML")
        elif m.get("mode") == "rich":
            html_text, media = design_html(d) if kind == "design" else nabor_html(d)
            await _edit_rich(m["chat_id"], m["message_id"], html_text, media, markup)
        elif kind == "design":
            png = images.render_table(d["title"], design_table_rows(d), d.get("note", ""))
            await bot.call("editMessageMedia", files={"jadval": ("jadval.jpg", png, "image/jpeg")},
                           chat_id=str(m["chat_id"]), message_id=str(m["message_id"]),
                           media={"type": "photo", "media": "attach://jadval", "caption": d["title"]},
                           reply_markup=markup)
        else:
            if d.get("photos"):
                await bot.call("editMessageCaption", chat_id=m["chat_id"], message_id=m["message_id"],
                               caption=nabor_caption(d), parse_mode="HTML", reply_markup=markup)
            else:
                await bot.call("editMessageText", chat_id=m["chat_id"], message_id=m["message_id"],
                               text=nabor_caption(d), parse_mode="HTML", reply_markup=markup)
        return True
    except TelegramError as e:
        if "not modified" in e.description:
            return True
        await _report(f"{d['title']}: post tahrirlanmadi, qaytadan joylanadi", e)
        return False


# ---------------- ko'rsatkich (indeks) postlari: BODEN va naborlar ----------------
async def publish_index(section_key):
    if config.ROTATION:
        return
    if section_key not in ("lenon", "boden") and not section_key.startswith("nabor"):
        return
    async with _lock("index:" + section_key):
        gid, thread = _target(section_key)
        info = store.s["index_msgs"].get(section_key)
        markup = {"inline_keyboard": [[{"text": "📒 Katalog", "url": catalog_url()}]]} if public_links() else None
        if True:
            btns = []
            for d in store.designs_in(section_key):
                link = store.post_link(d)
                if link:
                    btns.append({"text": d["title"].replace("LENON ", "").replace("BODEN ", ""), "url": link})
            rows = [btns[i:i + 3] for i in range(0, len(btns), 3)]
            if public_links():
                rows.append([{"text": "📒 Katalog", "url": catalog_url()}])
            markup = {"inline_keyboard": rows} if rows else None
        text_rich = index_html(section_key)
        text_plain = index_text(section_key)
        if info:
            try:
                if info.get("mode") == "rich":
                    await _edit_rich(info["chat_id"], info["message_id"], text_rich, [], markup)
                else:
                    await bot.call("editMessageText", chat_id=info["chat_id"], message_id=info["message_id"],
                                   text=text_plain, parse_mode="HTML", reply_markup=markup,
                                   link_preview_options={"is_disabled": True})
                return
            except TelegramError as e:
                if "not modified" in e.description:
                    return
                await bot.safe_delete(info["chat_id"], info["message_id"])
        if _rich_allowed():
            try:
                m = await _send_rich(gid, thread, text_rich, [], markup)
                store.s["index_msgs"][section_key] = {"chat_id": gid, "message_id": m["message_id"], "mode": "rich"}
                store.save()
                return
            except TelegramError as e:
                _note_rich_failure(e)
        m = await bot.send(gid, text_plain, message_thread_id=thread, reply_markup=markup)
        store.s["index_msgs"][section_key] = {"chat_id": gid, "message_id": m["message_id"], "mode": "text"}
        store.save()


# ---------------- to'liq tozalash: botning guruhdagi barcha postlarini o'chirish ----------------
def record_sent(chat_id, result):
    """tg.bot.sent_hook — guruhga yuborilgan har bir xabar raqamini eslab qoladi (keyin tozalash uchun)."""
    gid = store.settings.get("group_id")
    if not gid or str(chat_id) != str(gid):
        return
    ids = store.s.setdefault("sent_ids", [])
    for r in (result if isinstance(result, list) else [result]):
        if isinstance(r, dict) and r.get("message_id"):
            ids.append(r["message_id"])
    if len(ids) > 5000:
        del ids[:-5000]


async def wipe_group(uid=None, scan_back=1500):
    """Botning guruhdagi barcha postlarini o'chiradi: jadvallar, PDF lar, ro'yxatlar, yo'riqnomalar —
    shu jumladan hisobda yo'q «adashgan» dublikatlar ham (oxirgi xabarlar orasidan bot yozganlari topiladi)."""
    st = store.settings
    gid = st.get("group_id")
    if not gid:
        return 0
    known = set(store.s.get("sent_ids", []))
    for d in store.designs.values():
        m = d.get("msg") or {}
        if m.get("message_id"):
            known.add(m["message_id"])
            known.update(m.get("extra_ids", []))
        pm = d.get("pdf_msg") or {}
        if pm.get("message_id"):
            known.add(pm["message_id"])
    for info in store.s.get("index_msgs", {}).values():
        if info and info.get("message_id"):
            known.add(info["message_id"])
    known.update(v for v in store.s.get("pins", {}).values() if v)

    # oxirgi xabar raqami
    probe = await bot.call("sendMessage", chat_id=gid, text="🧹", disable_notification=True)
    top = probe["message_id"]
    known.add(top)
    me = bot.me.get("id")
    owner = st.get("owner_id") or uid
    # hisobda yo'q bot xabarlarini topish: oxirgi xabarlarni egasiga jimgina forward qilib, kim yozganini tekshiramiz
    found, copies = set(), []
    lo = max(1, top - scan_back)
    if owner:
        for mid in range(top - 1, lo - 1, -1):
            if mid in known:
                continue
            try:
                m = await bot.call("forwardMessage", chat_id=owner, from_chat_id=gid, message_id=mid,
                                   disable_notification=True, _retries=6)
            except TelegramError as e:
                # himoyalangan (nusxalab bo'lmaydigan) xabar: botniki ekanini tahrirlash orqali bilamiz —
                # bot faqat o'z xabarini tahrirlay oladi («o'zgarmadi» javobi ham — botniki degani)
                if "protect" in str(e).lower() or "can't be forwarded" in str(e).lower():
                    try:
                        await bot.call("editMessageReplyMarkup", chat_id=gid, message_id=mid,
                                       reply_markup={"inline_keyboard": []}, _retries=6)
                        found.add(mid)
                    except TelegramError as e2:
                        if "not modified" in str(e2).lower():
                            found.add(mid)
                continue
            copies.append(m["message_id"])
            if ((m.get("forward_origin") or {}).get("sender_user") or {}).get("id") == me:
                found.add(mid)
            if len(copies) >= 90:
                await _del_many(owner, copies)
                copies = []
        await _del_many(owner, copies)
    targets = sorted(known | found)
    await _del_many(gid, targets)
    # hisobni tozalash
    for d in store.designs.values():
        d["msg"] = None
        d.pop("pdf_msg", None)
    store.s["index_msgs"] = {}
    store.s["pins"] = {}
    store.s["sent_ids"] = []
    store.save()
    return len(targets)


async def _del_many(chat_id, ids):
    ids = list(ids)
    for i in range(0, len(ids), 100):
        part = ids[i:i + 100]
        try:
            await bot.call("deleteMessages", chat_id=chat_id, message_ids=part)
        except TelegramError:
            for x in part:
                await bot.safe_delete(chat_id, x)


# ---------------- yo'riqnoma: katalogdan qanday foydalanish (bo'limdagi oxirgi post) ----------------
GUIDE_TEXT = (
    "📒 <b>LENON KATALOGI — qanday foydalaniladi?</b>\n\n"
    "1️⃣ Pastdagi <b>«📒 Katalogni ochish»</b> tugmasini bosing.\n"
    "2️⃣ Kerakli dizaynni tanlang (masalan <b>01-AL</b>) — har bir mahsulotning rasmi, kodi va narxi chiqadi.\n"
    "3️⃣ Mahsulotni bossangiz — rasmi katta bo'lib ochiladi.\n\n"
    "🔍 <b>Tez qidirish:</b> katalog tepasidagi qatorga qisqa yozing — masalan <code>ta to 9</code> → Tar tosh 9.\n"
    "📋 <b>Jadvalda</b> mahsulot nomini bossangiz — o'sha mahsulot rasmi ochiladi.\n"
    "📄 <b>PDF</b> — har jadval tagidagi fayl: butun dizayn katalogi, yuklab olib saqlash mumkin.\n\n"
    "Belgilar: ❌ <b>Qolmadi</b> — hozir yo'q · ✅ <b>Keldi</b> — yana bor · 🆕 — yangi mahsulot"
)


async def publish_guide(section_key, pin=True):
    """Bo'limga yo'riqnoma + katalog tugmasi bilan xabar qo'yadi (eskisini o'chiradi) va tepaga mahkamlaydi."""
    gid, thread = _target(section_key)
    pins = store.s.setdefault("pins", {})
    old = pins.pop(section_key, None)
    if old:
        try:
            await bot.call("unpinChatMessage", chat_id=gid, message_id=old)
        except TelegramError:
            pass
        await bot.safe_delete(gid, old)
    if not public_links():
        store.save()
        return          # katalog tugmalari o'chirilgan — yo'riqnoma ham kerak emas
    rows = []
    if public_links():
        rows.append([{"text": "📒 Katalogni ochish", "url": catalog_url()}])
    m = await bot.send(gid, GUIDE_TEXT, message_thread_id=thread, disable_notification=True,
                       reply_markup={"inline_keyboard": rows} if rows else None)
    pins[section_key] = m["message_id"]
    store.save()
    if pin:
        try:
            await bot.call("pinChatMessage", chat_id=gid, message_id=m["message_id"], disable_notification=True)
        except TelegramError:
            pass
    return m["message_id"]


async def finish_section(section_key):
    """Bo'lim oxiri: avval jadvallar ro'yxati (indeks), eng oxirida — yo'riqnoma va katalog havolasi."""
    info = store.s["index_msgs"].pop(section_key, None)
    if info:
        await bot.safe_delete(info["chat_id"], info["message_id"])
    await publish_index(section_key)
    await asyncio.sleep(1.5)
    await publish_guide(section_key)


# ---------------- kechiktirilgan (to'plab) yangilash ----------------
def queue_update(design_id: str, delay: float = 4):
    """Bir nechta o'zgarishni birlashtirib, postni bir marta yangilaydi."""
    key = "d:" + design_id
    t = _pending.get(key)
    if t and not t.done():
        t.cancel()
    _pending[key] = asyncio.get_event_loop().create_task(_later(delay, publish, design_id))
    d = store.designs.get(design_id)
    if d:
        queue_index(d["section"], delay + 3)


def queue_index(section_key: str, delay: float = 6):
    if section_key == "rasmlar":
        return
    key = "i:" + section_key
    t = _pending.get(key)
    if t and not t.done():
        t.cancel()
    _pending[key] = asyncio.get_event_loop().create_task(_later(delay, publish_index, section_key))


REBUILD = {"on": False}


async def _later(delay, fn, arg):
    try:
        await asyncio.sleep(delay)
        while REBUILD["on"]:
            await asyncio.sleep(10)
        await fn(arg)
    except asyncio.CancelledError:
        pass
    except NotConfigured:
        pass
    except Exception as e:  # noqa
        await _report(f"Guruhga joylashda xato ({arg})", e)


async def strip_catalog_buttons():
    """Bir martalik: guruhdagi mavjud postlardan «📒 Katalog» tugmalarini olib tashlash va
    «LENON KATALOGI — qanday foydalaniladi?» yo'riqnomalarini o'chirish (egasi so'rovi bilan)."""
    gid = store.settings.get("group_id")
    if not gid:
        return
    # 1) yo'riqnoma postlari (mahkamlangan) — o'chiriladi
    pins = store.s.setdefault("pins", {})
    for key, mid in list(pins.items()):
        if mid:
            try:
                await bot.call("unpinChatMessage", chat_id=gid, message_id=mid)
            except TelegramError:
                pass
            await bot.safe_delete(gid, mid)
        pins.pop(key, None)
    store.save()
    # 2) bo'lim ro'yxatlari — tugmasiz qilib qayta yoziladi
    for key in list(store.s.get("index_msgs", {}).keys()):
        try:
            await publish_index(key)
        except Exception as e:  # noqa
            log.warning("ro'yxat yangilanmadi %s: %s", key, e)
        await asyncio.sleep(1)
    # 3) jadval postlari — faqat agent tugmalari qoladi
    for d in list(store.designs.values()):
        m = d.get("msg") or {}
        if not m.get("message_id"):
            continue
        try:
            await bot.call("editMessageReplyMarkup", chat_id=m.get("chat_id", gid), message_id=m["message_id"],
                           reply_markup=keyboard(d) or {"inline_keyboard": []})
        except TelegramError:
            pass
        await asyncio.sleep(0.4)


async def strip_old_buttons(scan_back=2000):
    """Bir martalik: guruhdagi hisobda yo'q eski bot xabarlaridan (masalan «📢 Katalog yangilandi»)
    tugmalarni olib tashlash. Jadval va ro'yxat postlariga tegilmaydi (ularda kerakli tugmalar bor)."""
    gid = store.settings.get("group_id")
    if not gid:
        return 0
    keep = set()
    for d in store.designs.values():
        m = d.get("msg") or {}
        if m.get("message_id"):
            keep.add(m["message_id"])
    for info in store.s.get("index_msgs", {}).values():
        if info and info.get("message_id"):
            keep.add(info["message_id"])
    probe = await bot.call("sendMessage", chat_id=gid, text="🧹", disable_notification=True)
    top = probe["message_id"]
    await bot.safe_delete(gid, top)
    n = 0
    for mid in range(top - 1, max(1, top - scan_back) - 1, -1):
        if mid in keep:
            continue
        try:
            await bot.call("editMessageReplyMarkup", chat_id=gid, message_id=mid,
                           reply_markup={"inline_keyboard": []}, _retries=6)
            n += 1
        except TelegramError:
            pass
        await asyncio.sleep(0.05)
    return n
