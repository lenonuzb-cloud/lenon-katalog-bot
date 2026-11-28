"""LENON_UZ: iBox'dagi, botda yo'q tovarlarni katalogga bir marta qo'shish (ibox_import.json).

Guruhga post chiqarmaydi — tovarlar faqat katalogga va aylantirish navbatiga tushadi.
Avval bo'lim/dizayn/mahsulotlar yaratiladi, keyin rasmlar fon rejimida birma-bir yuklanadi
(server qayta yonsa ham qolgan rasmlar davom etadi)."""
import asyncio
import json
import logging
import os
import re

from aiohttp import ClientSession, ClientTimeout

import config
from store import store

log = logging.getLogger("ibox_import")
FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ibox_import.json")
FLAG = "ibox_import_v1"
PENDING = "ibox_import_photos"


def _section_key(title: str, whole: bool) -> str:
    import ops
    for s in store.s["sections"]:
        if s["title"].lower() == title.lower():
            return s["key"]
    return ops.add_section(title, whole=whole)


def _existing_design(key: str, title: str):
    for d in store.designs_in(key):
        if d["title"].lower() == title.lower():
            return d["id"]
    return None


def build() -> dict:
    """Bo'lim, dizayn va mahsulotlarni yaratadi. Natija: hisobot."""
    import ops
    import naborlar
    data = json.load(open(FILE, encoding="utf-8"))
    rep = {"sections": 0, "designs": 0, "items": 0, "skip": [], "photos": 0}
    pending = []
    known = {s["key"] for s in store.s["sections"]}
    for sec in data["sections"]:
        key = _section_key(sec["title"], bool(sec.get("whole")))
        if key not in known:
            rep["sections"] += 1
            known.add(key)
        whole = bool(sec.get("whole"))
        for des in sec["designs"]:
            did = _existing_design(key, des["title"]) if des.get("existing") else None
            if not did:
                did = ops.add_design(key, des["title"], whole=True if whole else None, new=False)
                rep["designs"] += 1
            d = store.designs[did]
            if whole:
                n = des.get("note") or {}
                d["note"] = naborlar.make_note(n.get("jami", ""), n.get("narxi", ""), n.get("kodi", ""))
                if not any(it.get("stock") for it in des["items"]):
                    store.set_stock(d, None, False)
                for it in des["items"]:
                    if it.get("photo"):
                        pending.append([did, None, it["photo"]])
                rep["items"] += 1
                continue
            for x in des["items"]:
                try:
                    it, _ = ops.add_item(did, "", x["name"], x.get("code", ""), x.get("price", ""),
                                         qty=x.get("qty", ""), new=False)
                except ops.OpError as e:
                    rep["skip"].append(f"{x['name']} {x.get('code', '')}: {e}")
                    continue
                rep["items"] += 1
                if not x.get("stock", True):
                    store.set_stock(d, it, False)
                if x.get("photo"):
                    pending.append([did, it["id"], x["photo"]])
    store.settings[FLAG] = __import__("time").time()
    store.settings[PENDING] = pending
    store.save()
    rep["photos"] = len(pending)
    return rep


async def _download(s, url):
    headers = {}
    tok = os.getenv("IBOX_TOKEN", "")
    for h in ({}, {"Authorization": f"Bearer {tok}"} if tok else None):
        if h is None:
            continue
        async with s.get(url, headers=h) as r:
            if r.status == 200:
                return await r.read()
            last = r.status
    raise RuntimeError(f"rasm yuklanmadi ({last})")


async def photos(owner):
    """Navbatdagi rasmlarni birma-bir qo'yadi: logo + mahsulot yozuvi, dizaynga ham qo'shiladi."""
    import images
    import ops
    from tg import bot
    done = fail = 0
    async with ClientSession(timeout=ClientTimeout(total=60)) as s:
        while store.settings.get(PENDING):
            did, iid, url = store.settings[PENDING][0]
            d = store.designs.get(did)
            try:
                if d and not d.get("deleted"):
                    it = None
                    if iid:
                        _, it = store.find_item(d, iid)
                    raw = await _download(s, url)
                    label = ops.item_label(d, it) if it else None
                    out = await asyncio.get_event_loop().run_in_executor(None, images.process, raw, True, label)
                    m = await bot.call("sendPhoto", files={"photo": ("rasm.jpg", out, "image/jpeg")},
                                       chat_id=str(owner), disable_notification="true")
                    fid = m["photo"][-1]["file_id"]
                    await bot.safe_delete(owner, m["message_id"])
                    if it is not None:
                        it["photo"] = fid
                    if len(d.get("photos") or []) < 10:
                        d.setdefault("photos", []).append(fid)
                    done += 1
            except Exception as e:  # noqa
                fail += 1
                log.warning("iBox rasm %s: %s", url, e)
            store.settings[PENDING].pop(0)
            if (done + fail) % 10 == 0:
                store.save()
            await asyncio.sleep(1.5)
    store.save()
    return done, fail


async def run():
    """Ishga tushganda: bir marta qo'shadi, keyin rasmlarni yuklaydi."""
    if not config.LENONUZ or not os.path.exists(FILE):
        return
    from tg import bot
    await asyncio.sleep(45)
    owner = store.settings.get("owner_id")
    if not owner:
        return
    if not store.settings.get(FLAG):
        try:
            rep = build()
        except Exception as e:  # noqa
            log.exception("iBox import")
            await bot.send(owner, f"⚠️ iBox tovarlarini qo'shishda xato: {e}")
            return
        txt = (f"📥 <b>iBox'dagi tovarlar katalogga qo'shildi</b> (guruhga chiqmaydi, navbati kelganda chiqadi)\n"
               f"Yangi bo'limlar: {rep['sections']} · dizaynlar: {rep['designs']} · tovarlar: {rep['items']}\n"
               f"🖼 Rasmlar yuklanmoqda: {rep['photos']} ta — tugagach xabar beraman.")
        if rep["skip"]:
            txt += "\n\nQo'shilmaganlar:\n" + "\n".join("• " + x for x in rep["skip"][:30])
        await bot.send(owner, txt)
    if store.settings.get(PENDING):
        done, fail = await photos(owner)
        await bot.send(owner, f"🖼 iBox rasmlari qo'yildi: {done} ta"
                       + (f" · yuklanmadi: {fail} ta" if fail else "") +
                       "\nRasmi yo'q tovarlarga rasmni katalogdan o'zingiz qo'shasiz.")
