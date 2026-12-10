"""照遊戲的任務指示（畫面右上角的旗子）推進劇情：走到目標、跟 NPC 說話、打訓練家／道館。
遇到的訓練家寶可夢等級跟主力寶可夢太接近（差不到 LV_GAP 級）時，不硬打，改去練等（train_plan）。

用法：
    python story_step.py            # 只看目前的任務、對手等級、要不要先練等（不動任何東西）
    python story_step.py --go       # 推進劇情（最多 --steps 步），需要練等時自動去練等並停下
    python story_step.py --go --steps 20

遊戲內部（data/tujuan.js）：
- g.cerita.tujuan：目前任務 {teks, peta（目標地圖，沒有＝目前地圖）, x, y（目標格）, npc（要找的 NPC 的 idCerita）}
- teksTujuan(g, tujuan)：任務文字（道館任務會附「Lv N+」）；gymTujuan(tujuan, 徽章)：任務指向的道館／聯盟
- 訓練家 NPC：npc.petarung，隊伍 npc.tim（含 level），g.sudahKalah(npc) 打過了沒；對戰中 g.tanding
- g.interaksi()：等同按空白鍵（推進對話、跟面前的 NPC 說話）
- 對戰時不能用 Auto（訓練家戰），用技能鍵 1–4 出招、5–8 換寶可夢（和 wb_watch 一樣）

結束狀態（印在最後一行 JSON 的 hasil）：
- train：對手太強，已去練等（主力寶可夢比對手最高等級高不到 LV_GAP 級）
- blocked：走不到（例如要坐船、要特殊道具）
- stuck：同一個任務做了幾次都沒有進展
- kalah：對戰輸了
- selesai：步數用完（還可以再跑）
"""
import argparse
import json
import os
import sys
import time

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import return_spot as rs

LV_GAP = 5               # 主力寶可夢要比對手最高等級高這麼多級才去打（使用者定的；2026-12-07 從 10 改成 5）
HP_MIN_FIGHT = 0.5       # 派去打訓練家的寶可夢 HP 至少要這個比例；不夠就先回寶可夢中心
BLOCK_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "story_block.json")


def load_blocks() -> dict:
    """擋路的訓練家（輸過、還沒打贏的）：{npcId: {nama, peta, lawan:[{dex, lv}]}}"""
    try:
        with open(BLOCK_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_blocks(b: dict) -> None:
    with open(BLOCK_FILE, "w", encoding="utf-8") as f:
        json.dump(b, f, ensure_ascii=False, indent=1)
STEP_TRIES = 3           # 同一個任務最多試幾次
BATTLE_TIMEOUT = 600     # 一場對戰最多幾秒
SKILL_INTERVAL = 1.2
HEAL_AT = 0.35           # 出戰寶可夢 HP 低於這個比例就用回復招式（月光等）
LIGA_FULL = 0.9          # 四天王／冠軍：隊伍有誰 HP 低於這個比例就先回聯盟大廳補滿

# 目前任務＋對手等級
JS_OBJ = """async () => {
    const g = globalThis.__pwGame, T = await import('/src/data/tujuan.js');
    const tj = g.cerita?.tujuan;
    if (!tj) return null;
    // 任務只寫座標、那一格站著劇情登記的 NPC（例：「把 7 隻呆呆王交給阿筆」指向 bugsy_samping 站的格子）：
    // 當成任務 NPC（走到旁邊說話；不是訓練家就不套道館等級門檻）
    let diTitik = null;
    if (!tj.npc && Number.isInteger(tj.x)) {
        diTitik = (g.cerita?.npc || []).find(x => x.peta === (tj.peta || g.peta.nama) && x.x === tj.x && x.y === tj.y
            && x.peran !== 'pelatih' && (() => { try { return g.cerita.cek(x.syarat || ''); } catch (e) { return false; } })()) || null;
    }
    let gym = null;
    try {
        // 任務 NPC 不是訓練家（支線任務的 NPC、劇情登記的 NPC 角色不是 pelatih）：要做的是說話／接任務，
        // 不是對戰，不套道館的等級門檻（2026-12-07「到河道找阿筆的弟子」「到河道北邊找阿筆」都被遊戲歸在
        // 阿筆道館 Lv104+，腳本因此先去練等）
        const defNpc = tj.npc ? (g.cerita?.npc || []).find(x => x.id === tj.npc) : diTitik;
        const sqNpc = /^sq_/.test(tj.npc || '') || (!!defNpc && defNpc.peran !== 'pelatih');
        // 任務 NPC 是一般訓練家（不是館主）：看他自己的隊伍，不套道館等級（2026-12-09「去燈塔查看奇怪的人」
        // 被歸在阿蜜道館 Lv120+，燈塔的火箭隊才 Lv110～118，腳本因此先去練等）
        const lawanNpc = !!defNpc && defNpc.peran === 'pelatih' && !defNpc.gym;
        let a = (sqNpc || lawanNpc) ? null : T.gymTujuan(tj, g.cerita?.keadaanLencana);
        if (!a && !sqNpc && !lawanNpc && Number.isInteger(tj.x)) {
            // 任務文字已經翻成中文，gymTujuan 的對照表對不上：改看任務目標那一格的門通到哪張地圖（gym_xxx）
            const G = await import('/src/data/gym.js'), P = g.dunia?.peta?.[tj.peta || g.peta.nama];
            const prop = (o, k) => (o.properties || []).find(q => q.name === k)?.value;
            const pintu = (P?.objek || []).find(o => o.type === 'pintu' && Math.floor(o.x / 16) === tj.x && Math.floor(o.y / 16) === tj.y);
            const ke = pintu && prop(pintu, 'ke_map');
            const semua = Array.isArray(G.GYM) ? G.GYM : Object.values(G.GYM || {});
            a = ke ? semua.find(x => x?.peta === ke || (x?.anggota || []).some(m => m.peta === ke)) || null : null;
            // 目標格直接是道館館主（例：「到蔚藍道館挑戰阿速」指向 gym_lazuardi 的 (5,4)，館主 NPC 有 gym 屬性），
            // 或任務地圖本身就是道館。2026-12-07 沒認出來，一直想走到館主站的那一格，每步等 3 分鐘逾時
            if (!a) {
                const kepala = (P?.objek || []).find(o => o.type === 'npc' && prop(o, 'gym')
                    && Math.floor(o.x / 16) === tj.x && Math.floor(o.y / 16) === tj.y);
                const id = kepala && prop(kepala, 'gym');
                a = (id && (G.gymId?.(id) || semua.find(x => x?.id === id)))
                    || semua.find(x => x?.peta === (tj.peta || g.peta.nama)) || null;
            }
            if (a && G.sudahMenang?.(g.cerita?.keadaanLencana, a.id)) a = null;
        }
        if (!a && !sqNpc && !lawanNpc) {
            // 人在四天王的房間裡：任務只剩文字（cerita_b24 的 masukPeta 進房間後 aturTujuan({teks})，沒有地圖、座標），
            // gymTujuan 對不上 → 看目前房間屬於哪個聯盟。2026-12-10 城都聯盟打倒梨花後沒往下一間走，stuck
            const G = await import('/src/data/gym.js'), semua = Array.isArray(G.GYM) ? G.GYM : Object.values(G.GYM || {});
            a = semua.find(x => (x?.anggota || []).some(m => m.peta === g.peta.nama)) || null;
            if (a && G.sudahMenang?.(g.cerita?.keadaanLencana, a.id)) a = null;
        }
        if (a) {
            const tims = a.anggota ? a.anggota.flatMap(m => m.tim || []) : (a.tim || []);
            gym = {id: a.id, nama: a.nama, ace: a.ace, lvMaks: Math.max(0, ...tims.map(x => x[1] || 0)),
                   lawan: tims.map(x => ({dex: x[0], lv: x[1]})),
                   peta: a.peta || (a.anggota || []).map(m => m.peta).filter(Boolean)};
        }
    } catch (e) {}
    let titik = null;
    try { titik = T.titikTujuan(g); } catch (e) {}
    // 任務座標就在出口旁邊（例：「穿過西邊的缺口前往峽谷道路」指向遠古遺跡 (1,31) 的落石擋路物，
    // 出口在 (0,30)～(0,33)）：要的是穿過出口，走到那一格本身可能走不到
    let keluarDekat = null;
    try {
        if (Number.isInteger(tj.x)) {
            const P = g.dunia?.peta?.[tj.peta || g.peta.nama];
            const prop = (o, k) => (o.properties || []).find(q => q.name === k)?.value;
            // 劇情鎖住的門（門前有 penghalang 指向這扇門，例：珊瑚洞窟 B1F「進入底下的基地」指向 (30,25)，
            // 基地樓梯在 (30,27)、柵欄在 (30,26)，打完潛水員的支線才打開）：任務座標在門前 2 格內也算
            const gembok = new Set((P?.objek || []).filter(o => o.type === 'penghalang' && prop(o, 'pintu')).map(o => prop(o, 'pintu')));
            // 任務座標就是門前要站的那一格（門的 arah 從那一格走進去）：要的是進門。
            // 2026-12-10「進入聯盟之路盡頭的寶可夢聯盟」指向 (20,11)，聯盟的門在 (20,10)、arah=atas；
            // 遊戲（cerita_b24 的 masukPeta）要進了聯盟大廳任務才會換，站在門前會一直 stuck
            const VEC = {atas: [0, -1], bawah: [0, 1], kiri: [-1, 0], kanan: [1, 0]};
            const depan = o => { const v = VEC[prop(o, 'arah')]; return !!v && Math.floor(o.x / 16) === tj.x + v[0] && Math.floor(o.y / 16) === tj.y + v[1]; };
            const k = (P?.objek || []).find(o => {
                const pintu = o.type === 'pintu' && (gembok.has(prop(o, 'label')) || depan(o));
                if ((o.type !== 'keluar' && !pintu) || !prop(o, 'ke_map')) return false;
                const x0 = Math.floor(o.x / 16), y0 = Math.floor(o.y / 16);
                const x1 = x0 + Math.max(1, Math.round((o.width || 16) / 16)) - 1, y1 = y0 + Math.max(1, Math.round((o.height || 16) / 16)) - 1;
                return Math.max(x0 - tj.x, 0, tj.x - x1) + Math.max(y0 - tj.y, 0, tj.y - y1) <= (pintu ? 2 : 1);
            });
            keluarDekat = k ? prop(k, 'ke_map') : null;
        }
    } catch (e) {}
    const npcId = tj.npc || diTitik?.id || null;
    const n = npcId ? (g.npc || []).find(x => x.idCerita === npcId) : null;
    const lvTim = t => Math.max(0, ...(t || []).map(m => m.level || (Array.isArray(m) ? m[1] : 0) || 0));
    // 打過了沒：四天王／冠軍看聯盟這一輪的進度（cerita 的 'liga.putaran' = "liga_1:已打倒幾位:…"），
    // 不看 sudahKalah —— 上一輪（走出大廳被重來）打倒的紀錄會留著，2026-12-06 因此跳過布魯諾、卡在鎖住的門
    let GM = null;
    try { GM = await import('/src/data/gym.js'); } catch (e) {}
    const kalah = x => {
        const m = x?.idCerita && GM?.anggotaLiga?.(x.idCerita);
        if (!m) return !!g.sudahKalah?.(x);
        const gy = GM.gymId?.(m.liga);
        if (gy && g.cerita?.keadaanLencana?.juara?.[gy.wilayah]) return true;
        const pt = /^(liga_\\d+):(\\d+)/.exec(g.cerita?.nilai?.('liga.putaran') || '');
        return !!pt && pt[1] === m.liga && +pt[2] > m.urut;
    };
    // 目前地圖上還沒打過的訓練家（走路時可能被搭話開打）
    const pelatih = (g.npc || []).filter(x => x.petarung && x.tim?.length && !kalah(x))
        .map(x => ({id: x.idCerita || null, nama: x.nama, x: x.x, y: x.y, lvMaks: lvTim(x.tim),
                    lawan: x.tim.map(m => ({dex: m.dex, lv: m.level}))}));
    let teks = tj.teks;
    try { teks = T.teksTujuan(g, tj); } catch (e) {}
    return {teks, peta: tj.peta || g.peta.nama, x: tj.x ?? null, y: tj.y ?? null, npc: npcId,
            npcAda: n ? {nama: n.nama, x: n.x, y: n.y, petarung: !!n.petarung, lvMaks: lvTim(n.tim),
                         kalah: kalah(n), lawan: (n.tim || []).map(m => ({dex: m.dex, lv: m.level}))} : null,
            ligaTahap: +((/^liga_\\d+:(\\d+)/.exec(g.cerita?.nilai?.('liga.putaran') || '') || [])[1] || 0),
            gym, titik, keluarDekat, here: g.peta.nama, judul: g.judulPeta?.(tj.peta || g.peta.nama),
            pelatih, lvUtama: Math.max(0, ...g.tim.map(m => m.level)),
            utama: (g.tim.reduce((a, m) => (!a || m.level > a.level ? m : a), null) || {}).nama};
}"""

# 對話：一般對話往下；選擇題選「是／YA」那個（沒有就選預設）
JS_TALK = """() => {
    const g = globalThis.__pwGame, d = g.dialog;
    if (!d?.terbuka) return false;
    try {
        if (d.memilih) {
            const l = d.pilihan.daftar || [];
            let i = l.findIndex(s => /^(YA|是|好|Yes|OK|確定|要)/i.test(String(s?.teks ?? s?.nama ?? s).trim()));
            if (i < 0) i = d.pilihan.kursor ?? 0;
            d.pilih(i);
        } else g.interaksi();
    } catch (e) { return false; }
    return true;
}"""

# 交出寶可夢的畫面（例：「把驚角鹿帶到蔚藍市交給阿速」，對話後開 PC 畫面的交出模式，layarPc.serah）：
# 只選遊戲允許交的（alasanPilih 沒有理由擋：種類對、不是閃光／最愛…），優先選劇情記住的那隻（benderaMon），
# 其次等級最低的；數量要剛好（tepat）。交完（mode 'pesan'）就關掉。2026-12-07 這個畫面開著卡了 9 分鐘
JS_SERAH = """() => { const g = globalThis.__pwGame, L = g.layarPc;
    if (!L?.terbuka || !L.serah) return null;
    if (L.mode === 'tunggu') return 'wait';
    if (L.serah.lengkap || L.mode === 'pesan') { L.tutup(g); return 'tutup'; }
    const q = L.serah.q || {}, want = q.benderaMon ? g.cerita.nilai(q.benderaMon) : null;
    const sisa = Object.values(L.serah.sisa || {}).reduce((a, b) => a + (b > 0 ? b : 0), 0);
    L.saring = null;
    const cand = [];
    (g.pc.kotak || []).forEach((b, k) => (b?.isi || []).forEach((m, s) => {
        if (m && !L.alasanPilih(g, m, L.slotPilih({k, s}))) cand.push({k, s, lv: m.level, pri: m.pribadi === want ? 0 : 1});
    }));
    cand.sort((a, b) => a.pri - b.pri || a.lv - b.lv);
    const pick = cand.slice(0, sisa);
    if (!sisa || pick.length < sisa) { L.tutup(g); return 'kurang:' + pick.length + '/' + sisa; }
    L.massal.clear();
    L.jalankanSerah(g, pick.map(x => ({k: x.k, s: x.s})));
    return 'serah:' + pick.length; }"""

JS_INTERACT ="() => { const g = globalThis.__pwGame; g.interaksi(); return !!(g.dialog?.terbuka || g.tanding || g.layarAktif); }"

# 目前地圖上頭上有「!」（支線任務可以接）的 NPC，最近的先
JS_NPC_SERU = """() => { const g = globalThis.__pwGame, me = g.pemain;
    const def = (n) => (g.cerita?.npc || []).find(d => d.id === n.idCerita);   // 「!」記號在劇情登記的 NPC 上（tanda）
    const l = (g.npc || []).filter(n => { try { return (n.tanda || def(n)?.tanda)?.() === '!'; } catch (e) { return false; } })
        .map(n => ({id: n.idCerita || null, nama: n.nama, x: n.x, y: n.y, d: Math.abs(n.x - me.x) + Math.abs(n.y - me.y)}))
        .sort((a, b) => a.d - b.d);
    return l[0] || null; }"""

JS_NPC_POS = """(id) => { const n = (globalThis.__pwGame.npc || []).find(x => x.idCerita === id);
    return n ? [n.x, n.y] : null; }"""

JS_BATTLE = """() => {
    const g = globalThis.__pwGame, T = g.tanding, m = g.tim[g.aktif];
    if (!T) return null;
    return {fase: T.fase || null, npc: T.npc?.nama, aktif: g.aktif, urut: g.urutTim(),
            npcLvMaks: Math.max(0, ...(T.npc?.tim || []).map(x => x.level || 0)),
            lvUtama: Math.max(0, ...g.tim.map(x => x.level)),
            hp: m?.hp ?? 0, maks: m?.stat?.hp || 1,
            tim: g.tim.map((x, i) => ({i, nama: x.nama, lv: x.level, hp: x.hp})),
            // T.mon 是場上的物件，HP 在 T.mon.mon（寶可夢資料）裡
            lawan: T.mon ? {nama: T.mon.nama, dex: T.mon.dex, lv: T.mon.level, hp: T.mon.mon?.hp ?? T.mon.hp,
                            maks: T.mon.mon?.stat?.hp || T.mon.stat?.hp || 1, sp: Math.round(T.mon.nilaiSp ?? 0),
                            tipe: T.mon.tipe} : null,
            potionNpc: T.potionNpc || 0, jatahPotion: T.jatahPotion || 0,
            npcTim: (T.npc?.tim || []).map(x => ({dex: x.dex, lv: x.level})),
            npcId: T.npc?.idCerita || T.npc?.id || T.npc?.nama, peta: g.peta?.nama,
            sisa: (T.sisa || []).filter(Boolean).length, dialog: !!g.dialog?.terbuka};
}"""

# 出戰寶可夢評分最高的攻擊招式、回復招式在第幾格（和 wb_watch 一樣的評分）
# 招式要 SP、用完有冷卻（遊戲 battle/cooldown.js 的 statusJurus：alasan 'sp'／'cooldown'／'larangan'…），
# 按了沒準備好的招式什麼都不會發生。以前只按「威力最高」的那招、不看對手屬性：2026-12-10 對柳伯（冰系）
# 蚊香泳士一直按水炮（水打冰／水 ×0.5、SP 要很多），一隻都沒打倒就用完 5 瓶藥輸了。
# 現在只挑準備好的招式，乘上對目前對手的屬性相剋（訓練家戰看 tanding.mon，野生看出戰寶可夢鎖定的目標）
JS_SLOTS = """async (foeTipe) => {
    const g = globalThis.__pwGame, m = g.tim[g.aktif], p = g.pendamping, D = g.data;
    if (!m) return null;
    let st = [];
    try {
        const C = globalThis.__pwCd || (globalThis.__pwCd = await import('/src/battle/cooldown.js'));
        if (p?.mon === m) st = C.statusJurus(g, p) || [];
    } catch (e) {}
    const ft = foeTipe || g.tanding?.mon?.tipe || p?.target?.mon?.tipe || null;
    // SP 是瓶頸：2026-12-10 蚊香泳士一直按 SP 10 的水槍（對白海獅 ×0.5），SP 永遠存不到吸取拳的 35，
    // 60 秒只出了 3 次吸取拳。所以用「每點 SP 的傷害」挑：最划算的那招 SP 不夠就等，
    // 只有其他準備好的招式每點 SP 傷害有它的 8 成以上才先按
    const rows = [];
    let heal = null, healSiap = false;
    m.jurus.forEach((id, i) => {
        const j = D.dataJurus(id);
        if (!j) return;
        const s = st.find(x => x.slot === i), siap = !s || s.siap;
        if ((j.efek || []).some(e => e.jenis === 'pulih')) { heal = i + 1; healSiap = siap; return; }
        if (!j.power || j.kat === 'status') return;
        const ef = ft && ft.length ? D.efektif(j.tipe, ft) : 1;
        const v = j.power * (j.pengali ?? 1) * (m.tipe.includes(j.tipe) ? 1.5 : 1) * Math.min(1, (j.akurasi || 100) / 100) * ef;
        rows.push({slot: i + 1, v: Math.round(v), per: v / Math.max(1, s?.sp ?? j.sp ?? 1), nama: j.nama, ef, siap,
                   alasan: s?.alasan || null});
    });
    const kena = rows.filter(r => r.v > 0);
    const bestAll = kena.sort((a, b) => b.per - a.per || b.v - a.v)[0] || null;
    let best = null;
    if (bestAll?.siap) best = bestAll;
    else if (bestAll) best = kena.filter(r => r.siap && r.per >= bestAll.per * 0.8).sort((a, b) => b.v - a.v)[0] || null;
    if (!kena.length) best = rows.find(r => r.siap) || null;   // 全都打不到（免疫）就隨便按一招
    return {best, heal, healSiap, bestAll, sp: p?.mon === m ? Math.round(p.nilaiSp ?? 0) : null};
}"""

# 隊伍每一隻對上對手隊伍的屬性評分：(最好的攻擊招式 威力×係數×本系×相剋) ÷ (對手屬性打牠的最大倍率)，對每隻對手平均。
# 例：霸王花對大嘴蝠：草招式 ×0.25、被飛行 ×2 → 很低；白海獅對大嘴蝠：冰 ×2、普通 → 很高
JS_MATCH = """(foes) => {
    const g = globalThis.__pwGame, D = g.data;
    const ft = foes.map(f => ({...f, tipe: f.tipe || D.spesies(f.dex)?.tipe || []}));
    const maxLv = Math.max(0, ...ft.map(f => f.lv || 0));
    return g.tim.map((m, i) => {
        const mv = m.jurus.map(id => D.dataJurus(id)).filter(j => j && j.power && j.kat !== 'status');
        let s = 0;
        for (const f of ft) {
            const atk = Math.max(0, ...mv.map(j => j.power * (j.pengali ?? 1) * (m.tipe.includes(j.tipe) ? 1.5 : 1) * D.efektif(j.tipe, f.tipe)));
            const def = Math.max(0.25, ...f.tipe.map(t => D.efektif(t, m.tipe)));
            s += atk / def;
        }
        return {i, nama: m.nama, lv: m.level, hp: m.hp, maks: m.stat?.hp || 1, skor: Math.round(ft.length ? s / ft.length : 0), gap: m.level - maxLv};
    }).sort((a, b) => b.skor - a.skor);
}"""

# 訓練家對戰中玩家也能用藥（遊戲 konfig ATURAN_BATTLE：只限傷藥／好傷藥／厲害傷藥／全滿藥，每場最多 5 次）。
# 道館館主自己有 5 瓶厲害傷藥／全滿藥、HP 30% 以下就用（aturan_battle 的 jatahPotionNpc，tingkat「kuat」），
# 我們不用藥的話一隻一隻被耗掉（2026-12-09 巨蔓藤 Lv126 對小茜 Lv105～108 連輸 3 次）
BATTLE_POTIONS = ["hyper_potion", "max_potion", "super_potion", "potion"]
JS_POTION = """async (urut) => {
    const g = globalThis.__pwGame, m = g.tim[g.aktif];
    if (!m || m.hp <= 0) return null;
    const P = globalThis.__pwPakai || (globalThis.__pwPakai = await import('/src/data/pakai_item.js'));
    const id = urut.find(k => g.tas.jumlah(k) > 0);
    if (!id) return {ok: false, pesan: 'tidak ada'};
    const r = P.pakaiItem(g, id, g.aktif);
    return {ok: !!r?.ok, id, pesan: r?.pesan || null, hp: m.hp, maks: m.stat?.hp};
}"""
POTION_MAX = 5

# 支線任務「趕走躁動的寶可夢」（遊戲 sub_quest.js 的 jenis:"kalahkan"、target.rocket 帶 liar:true）：
# 目標是任務地圖上指定座標的野生寶可夢（spawn 物件帶 sqLiar，不會消失），打倒才算（sub_quest_alur 的 kalahLiar）。
# 任務只給座標、沒有 NPC，以前會被當成「沒有訓練家」等劇情動畫 → stuck（2026-12-09 遠古遺跡的夢妖、黑暗鴉）
JS_SQ_LIAR = """(xy) => {
    const g = globalThis.__pwGame, pm = g.pemain;
    const c = (g.spawn?.daftar || []).filter(n => n.sqLiar && n.mon && n.mon.hp > 0);
    if (!c.length) return null;
    const d = n => xy ? Math.abs(n.x - xy[0]) + Math.abs(n.y - xy[1]) : Math.abs(n.x - pm.x) + Math.abs(n.y - pm.y);
    const n = c.sort((a, b) => d(a) - d(b))[0];
    globalThis.__pwTarget = n;
    return {x: Math.round(n.x), y: Math.round(n.y), nama: n.mon.nama, dex: n.mon.dex, lv: n.mon.level, hp: n.mon.hp,
            maks: n.mon.stat?.hp || 1, n: c.length};
}"""
JS_SQ_STATE = """() => {
    const g = globalThis.__pwGame, n = globalThis.__pwTarget, m = g.tim[g.aktif];
    return {gone: !n || !(g.spawn.daftar || []).includes(n) || !(n.mon?.hp > 0), hp: n?.mon?.hp ?? 0,
            maks: n?.mon?.stat?.hp || 1, me: m?.hp ?? 0, meMaks: m?.stat?.hp || 1, nama: m?.nama};
}"""

# 支線任務「調查／檢查 N 個地點」（遊戲 sub_quest.js 的 jenis:"periksa"、target.titik）：任務座標指向下一個還沒查的點
# （石碑等擺設，常常是牆），要走到旁邊面向它按調查鍵（game.js 互動 → alur.sq.periksaDi(x, y)）。
# 只走過去不會算（2026-12-09 遠古遺跡「0/3 已調查石碑」走到旁邊等劇情 → stuck）
JS_SQ_PERIKSA = """([x, y]) => {
    const g = globalThis.__pwGame, sq = g.alur?.sq, peta = g.peta?.nama;
    if (!sq?.aktif) return false;
    return sq.aktif().some(q => q.jenis === 'periksa' && q.target?.peta === peta
        && (q.target.titik || []).some(([a, b]) => a === x && b === y));
}"""
JS_PERIKSA_DO = """([x, y]) => !!globalThis.__pwGame.alur?.sq?.periksaDi(x, y)"""


def inspect_quest_point(page, log, dismiss, x: int, y: int) -> bool:
    log(f"  任務要調查 ({x},{y})，走過去調查")
    r = rs._walk_map(page, [p for p in rs._near(x, y, 1) if abs(p[0] - x) + abs(p[1] - y) == 1], None, dismiss)
    if r != "arrived":
        r = rs._walk_map(page, rs._near(x, y, 1), None, dismiss)
    if r != "arrived":
        log(f"  走不到調查地點 ({x},{y})：{r}")
        return False
    ok = page.evaluate(JS_PERIKSA_DO, [x, y])
    time.sleep(0.5)
    talk_through(page)
    log(f"  調查 ({x},{y})：{'ok' if ok else '沒有反應'}")
    return ok


def defeat_quest_wild(page, log, dismiss) -> str | None:
    """打倒任務指定的野生寶可夢。回傳 'menang'／'heal'（出戰的血不夠或倒下）／None（地圖上沒有）。"""
    import shiny_watch as sw
    obj_xy = page.evaluate("() => { const t = globalThis.__pwGame.cerita?.tujuan; return t && t.x != null ? [t.x, t.y] : null; }")
    # 被打倒或離開地圖後，遊戲 3 秒後才重新放出來，戰鬥中（路上被野生寶可夢纏住）不放 → 最多等 20 秒
    w = None
    t_w = time.time()
    while time.time() - t_w < 20:
        w = page.evaluate(JS_SQ_LIAR, obj_xy)
        if w:
            break
        time.sleep(1.5)
    if not w:
        return None
    # 依目標的屬性挑出戰（夢妖是幽靈、黑暗鴉是惡／飛行），不是用任務所屬道館（松葉）的隊伍來挑
    plan = plan_fight(page, [{"dex": w["dex"], "lv": w["lv"]}])
    if plan.get("pick"):
        switch_active(page, plan["pick"]["i"])
    m = page.evaluate(JS_SQ_STATE)
    if m["me"] < m["meMaks"] * HP_MIN_FIGHT:
        return "heal"
    log(f"  任務要打倒的野生寶可夢：{w['nama']} Lv{w['lv']} 在 ({w['x']},{w['y']})（還有 {w['n']} 隻）")
    return _fight_wild(page, log, dismiss, w)


def _fight_wild(page, log, dismiss, w: dict) -> str:
    """走到 globalThis.__pwTarget（w 是它的資訊）旁邊、鎖定開打，打到牠消失。回傳 'menang'／'heal'。"""
    import shiny_watch as sw
    r = rs._walk_map(page, rs._near(w["x"], w["y"], 2), None, dismiss)
    if r != "arrived":
        log(f"  走不到牠旁邊：{r}，在原地打")
    sw.release_companion(page)
    page.evaluate(sw.JS_ENGAGE)
    t0, last = time.time(), 0.0
    while time.time() - t0 < 180:
        st = page.evaluate(JS_SQ_STATE)
        if st["gone"]:
            log(f"  打倒了 {w['nama']}")
            return "menang"
        if st["me"] <= 0 or st["me"] < st["meMaks"] * HEAL_AT:
            sl = page.evaluate(JS_SLOTS) or {}
            if st["me"] > 0 and sl.get("heal"):
                page.keyboard.press(f"Digit{sl['heal']}")
                time.sleep(1.2)
                continue
            log(f"  {st['nama']} HP {st['me']}/{st['meMaks']}，先回寶可夢中心")
            sw.recall_companion(page)
            return "heal"
        if time.time() - last >= SKILL_INTERVAL:
            page.evaluate(sw.JS_ENGAGE)
            sl = page.evaluate(JS_SLOTS) or {}
            if (sl.get("best") or {}).get("slot"):
                page.keyboard.press(f"Digit{sl['best']['slot']}")
            last = time.time()
        time.sleep(0.3)
    log(f"  3 分鐘還沒打倒 {w['nama']}（HP {st['hp']}/{st['maks']}）")
    sw.recall_companion(page)
    return "heal"


# 收集掉落物的支線任務（jenis:"item"，例：「從赫拉克羅斯和阿利多斯身上收集 3 個元氣根」）：Auto 練等規定出戰的要會
# 吸取／回復，但那隻可能被任務目標剋（胡地 vs 蟲系），2026-12-09 瀑布山谷 100 分鐘回中心 15 趟才 2/3。
# 改成腳本只找目標種類打，依目標屬性派出戰的（噴火龍：火剋蟲、蟲打牠 ×0.25）
JS_WILD_DEX = """(dex) => {
    const g = globalThis.__pwGame, pm = g.pemain;
    const c = (g.spawn?.daftar || []).filter(n => n.mon && n.mon.hp > 0 && dex.includes(n.mon.dex) && !n.mon.shiny);
    if (!c.length) return null;
    const d = n => Math.abs(n.x - pm.x) + Math.abs(n.y - pm.y);
    const n = c.sort((a, b) => d(a) - d(b))[0];
    globalThis.__pwTarget = n;
    return {x: Math.round(n.x), y: Math.round(n.y), nama: n.mon.nama, dex: n.mon.dex, lv: n.mon.level, n: c.length};
}"""
HUNT_SEC = 20 * 60
HUNT_WAIT = 60


def hunt_item(page, log, set_auto, dismiss, f: dict) -> bool:
    """在任務地圖只打任務目標種類，收集到 f['jumlah'] 個就回傳 True；時間到、找不到目標回傳 False。"""
    item = f["item"]
    t0, t_seen = time.time(), time.time()
    log(f"  只找 {f['nama']} 的目標種類打（{f['ada']}/{f['jumlah']}），依目標屬性派出戰的")
    set_auto(page, False)
    while time.time() - t0 < HUNT_SEC:
        ada = page.evaluate("(k) => globalThis.__pwGame.tas.jumlah(k)", item)
        if ada >= f["jumlah"]:
            log(f"  {f['nama']} 收集好了（{ada}/{f['jumlah']}）")
            return True
        if page.evaluate("() => globalThis.__pwGame.peta.nama") != f["peta"]:
            if not rs.travel(page, log, dismiss, f["peta"]):
                return False
        w = page.evaluate(JS_WILD_DEX, f["dex"])
        if not w:
            if time.time() - t_seen > HUNT_WAIT:
                log(f"  {HUNT_WAIT} 秒沒看到目標種類")
                return False
            time.sleep(2)
            continue
        t_seen = time.time()
        plan = plan_fight(page, [{"dex": w["dex"], "lv": w["lv"]}])
        if plan.get("pick"):
            switch_active(page, plan["pick"]["i"])
        m = page.evaluate(JS_SQ_STATE)
        if m["me"] < m["meMaks"] * HP_MIN_FIGHT:
            if not heal_now(page, log, dismiss):
                return False
            continue
        log(f"  打 {w['nama']} Lv{w['lv']}（{ada}/{f['jumlah']}），派 {m['nama']}")
        if _fight_wild(page, log, dismiss, w) == "heal" and not heal_now(page, log, dismiss):
            return False
        time.sleep(1.5)
    log(f"  {HUNT_SEC // 60} 分鐘還沒收集好")
    return False


KEY_TO = {(1, 0): "ArrowRight", (-1, 0): "ArrowLeft", (0, 1): "ArrowDown", (0, -1): "ArrowUp"}


def plan_fight(page, foes: list) -> dict:
    """依屬性挑出戰寶可夢。回傳 {pick: 出戰的, train: 要練的（沒人夠格時）, rows: 全隊評分}。
    夠格＝比對手最高等級高 LV_GAP 級以上、沒倒下、屬性評分至少是全隊最好的一半；夠格的裡面挑評分最高的。
    沒人夠格就練「屬性評分×等級」最高的那隻（打得動、又不用從太低練起）。"""
    rows = page.evaluate(JS_MATCH, foes) if foes else []
    if not rows:
        return {"pick": None, "train": None, "rows": []}
    best = rows[0]["skor"] or 1
    layak = [r for r in rows if r["gap"] >= LV_GAP and r["skor"] >= best * 0.5]   # 等級、屬性都夠格
    ok = [r for r in layak if r["hp"] > r.get("maks", 1) * HP_MIN_FIGHT]
    if ok:
        return {"pick": ok[0], "train": None, "rows": rows}
    if layak:
        # 有夠格的，只是倒下或血量不夠 → 先回寶可夢中心，不是去練等
        return {"pick": None, "train": None, "heal": True, "rows": rows}
    return {"pick": None, "train": max(rows, key=lambda r: r["skor"] * r["lv"]), "rows": rows}


def switch_active(page, ti: int) -> bool:
    """把出戰換成隊伍第 ti 隻（技能鍵 5–8）。"""
    st = page.evaluate("() => { const g = globalThis.__pwGame; return {aktif: g.aktif, urut: g.urutTim()}; }")
    if st["aktif"] == ti:
        return True
    if ti not in st["urut"]:
        return False
    page.keyboard.press(f"Digit{5 + st['urut'].index(ti)}")
    time.sleep(0.8)
    return page.evaluate("() => globalThis.__pwGame.aktif") == ti


def talk_through(page, max_steps: int = 40) -> int:
    import shiny_watch as sw
    n = 0
    while n < max_steps:
        r = page.evaluate(JS_SERAH)
        if r:
            if r != "wait":
                sw.log(f"  交出寶可夢的畫面：{ {'tutup': '交完，關掉畫面'}.get(r, r) }")
            if str(r).startswith("kurang"):
                break
            n += 1
            time.sleep(1.0)
            continue
        # 升級想學新招（已有 4 招）：交給 shiny_watch 的處理（新招比最弱的強就學，否則放棄）
        if page.evaluate("() => !!globalThis.__pwGame.lupaJurus"):
            if not page.evaluate(sw.JS_DISMISS):
                break
        elif not page.evaluate(JS_TALK):
            break
        n += 1
        time.sleep(0.6)
    return n


def fight(page, log) -> str:
    """訓練家／道館對戰：按評分最高的攻擊招式，HP 低用回復招式，倒下換等級最高的。回傳 'menang'／'kalah'。"""
    st = page.evaluate(JS_BATTLE)
    if not st:
        return "menang"
    log(f"  對戰：{st['npc']}（剩 {st['sisa']} 隻）")
    page.evaluate("() => { globalThis.__pwFoe = globalThis.__pwGame.tanding?.npc || null; }")
    t0 = time.time()
    last = 0.0
    warned = False
    potions, potion_t = 0, 0.0
    # 對戰紀錄：對手換人／倒下、每 20 秒雙方 HP 與 SP、按了哪些招式（2026-12-10 輸給柳伯時只知道用了藥，看不出為什麼打不倒）
    foe_key, foe_hp0, npc_pot = None, 0, 0
    presses: dict[str, int] = {}
    last_log = time.time()

    def mmss() -> str:
        s = int(time.time() - t0)
        return f"{s // 60}:{s % 60:02d}"
    # 時間到但對戰還在進行就繼續打（畫面被降速時一場會打很久；以前時間到就當成輸了、丟下對戰不管），最多 3 倍時間
    while time.time() - t0 < BATTLE_TIMEOUT * 3:
        st = page.evaluate(JS_BATTLE)
        if not st:
            break
        lw = st.get("lawan")
        if lw and lw.get("hp") is not None:   # 剛丟出來（球還在飛）時 hp 還沒設定
            k = (lw["nama"], lw["lv"])
            if k != foe_key:
                if foe_key:
                    log(f"  [{mmss()}] 對手換下 {foe_key[0]}")
                foe_key, foe_hp0 = k, lw["hp"]
                log(f"  [{mmss()}] 對手派出 {lw['nama']} Lv{lw['lv']}（{'/'.join(lw.get('tipe') or [])}，HP {lw['hp']}/{lw['maks']}）")
            elif lw["hp"] <= 0 and foe_hp0 > 0:
                log(f"  [{mmss()}] 打倒 {lw['nama']}（剩 {st['sisa']} 隻）")
                foe_hp0 = 0
        if st.get("potionNpc", 0) > npc_pot:
            npc_pot = st["potionNpc"]
            log(f"  [{mmss()}] 對手用藥（第 {npc_pot}/{st.get('jatahPotion')} 次）")
        if time.time() - last_log >= 20:
            last_log = time.time()
            sl = page.evaluate(JS_SLOTS, (lw or {}).get("tipe")) or {}
            me = next((m for m in st["tim"] if m["i"] == st["aktif"]), {})
            b, ba = sl.get("best") or {}, sl.get("bestAll") or {}
            note = f"，最好的 {ba.get('nama')} 沒準備好（{ba.get('alasan')}）" if ba and ba.get("nama") != b.get("nama") else ""
            log(f"  [{mmss()}] 我方 {me.get('nama')} HP {st['hp']}/{st['maks']} SP {sl.get('sp')}｜"
                f"對手 {(lw or {}).get('nama')} HP {(lw or {}).get('hp')}/{(lw or {}).get('maks')}｜"
                f"出招 {b.get('nama')}（×{b.get('ef')}）{note}｜按過 {presses}")
        if not warned and time.time() - t0 >= BATTLE_TIMEOUT:
            warned = True
            log(f"  對戰超過 {BATTLE_TIMEOUT // 60} 分鐘還沒結束（畫面可能被降速），繼續打")
        if st["dialog"]:
            page.evaluate(JS_TALK)
            time.sleep(0.5)
            continue
        if st["hp"] <= 0:
            # 換對目前這隻對手屬性最有利的（評分×等級），不是單純等級最高的
            foe = [st["lawan"]] if st.get("lawan") else st.get("npcTim") or []
            rows = page.evaluate(JS_MATCH, foe) if foe else []
            alive = [r for r in rows if r["hp"] > 0 and r["i"] != st["aktif"]] or \
                [{"i": m["i"], "nama": m["nama"], "lv": m["lv"], "skor": 1} for m in st["tim"] if m["hp"] > 0 and m["i"] != st["aktif"]]
            if not alive:
                time.sleep(1)
                continue
            nxt = max(alive, key=lambda r: r["skor"] * r["lv"])
            if switch_active(page, nxt["i"]):
                log(f"  換 {nxt['nama']} Lv{nxt['lv']}")
            time.sleep(0.5)
            continue
        if time.time() - last >= SKILL_INTERVAL:
            sl = page.evaluate(JS_SLOTS, (st.get("lawan") or {}).get("tipe")) or {}
            low = st["hp"] < st["maks"] * HEAL_AT
            if low and not sl.get("heal") and potions < POTION_MAX and time.time() - potion_t >= 3:
                # 沒有回復招式：用藥（遊戲限制每場 5 次）
                potion_t = time.time()
                try:
                    r = page.evaluate(JS_POTION, BATTLE_POTIONS)
                except Exception as e:  # noqa: BLE001
                    r = {"ok": False, "pesan": str(e)[:80]}
                if r and r.get("ok"):
                    potions += 1
                    log(f"  用 {r['id']}（HP {st['hp']}/{st['maks']}，這場第 {potions} 次）")
                else:
                    log(f"  用藥失敗：{(r or {}).get('pesan')}")
                    potions = POTION_MAX  # 藥用完或不准用：這場不再試
            use_heal = bool(sl.get("heal") and sl.get("healSiap") and low)
            key = sl.get("heal") if use_heal else (sl.get("best") or {}).get("slot")
            if key:
                page.keyboard.press(f"Digit{key}")
                nm = "回復" if use_heal else (sl.get("best") or {}).get("nama")
                presses[nm] = presses.get(nm, 0) + 1
            last = time.time()
        time.sleep(0.3)
    log(f"  對戰結束（{mmss()}），按過的招式：{presses}，我方用藥 {potions} 次、對手用藥 {npc_pot} 次")
    talk_through(page)
    # 輸了會被送回寶可夢中心、隊伍回滿，所以不能看 HP；看這個訓練家有沒有被打敗
    won = page.evaluate("() => { const g = globalThis.__pwGame, n = globalThis.__pwFoe; return !!(n && g.sudahKalah?.(n)); }")
    return "menang" if won else "kalah"


# 第 11 章：打贏娜姿後拿到凱西，任務「按凱西按鈕瞬間移動到菜園」＝按畫面右上角的凱西圖示
# （遊戲的 alur.b11.teleport()；langsung 跳過「要跟凱西一起瞬間移動到真新鎮的菜園嗎？」的確認）。
# 戰鬥中、有畫面開著時不能瞬間移動（按鈕變灰，bisaTeleport() 為 false）
JS_ABRA = """(go) => {
    const b = globalThis.__pwGame.alur?.b11;
    if (!b?.abraBaru) return null;
    let bisa = false;
    try { bisa = !!b.bisaTeleport(); } catch (e) {}
    if (!go || !bisa) return {bisa, ok: false};
    let ok = false;
    try { ok = !!b.teleport({langsung: true}); } catch (e) {}
    return {bisa, ok};
}"""


def abra_teleport(page, log, set_auto, dismiss, timeout: float = 60) -> bool:
    """用凱西瞬間移動到真新鎮的菜園。成功（任務換下一個）回傳 True。"""
    import shiny_watch as sw
    log("  用凱西瞬間移動到真新鎮的菜園")
    set_auto(page, False)
    t0 = time.time()
    tried = False
    while time.time() - t0 < timeout:
        st = page.evaluate(JS_ABRA, False)
        if st is None:
            talk_through(page)  # 瞬間移動後的劇情對話
            log(f"  到了 {rs._state(page)['judul']}")
            return True
        if page.evaluate("() => !!globalThis.__pwGame.tarung?.aktif && !globalThis.__pwGame.tanding"):
            sw.recall_companion(page)  # 野生戰鬥中不能瞬間移動：叫回出戰寶可夢，讓戰鬥結束
        dismiss(page)
        if st["bisa"] and not tried:
            tried = page.evaluate(JS_ABRA, True).get("ok", False)
        talk_through(page)
        time.sleep(1.0)
    log("  凱西沒辦法瞬間移動（按鈕一直是灰的）")
    return False


def clear_wild_battle(page, log, timeout: float = 45) -> bool:
    """遊戲規定跟野生寶可夢戰鬥中不能挑戰訓練家（bisaBertanding 要 tarung 不在進行）。
    野生寶可夢纏上來時，讓出戰寶可夢用最強的招式把牠打倒，等戰鬥結束。結束了回傳 True。"""
    import shiny_watch as sw
    if not page.evaluate("() => !!globalThis.__pwGame.tarung?.aktif && !globalThis.__pwGame.tanding"):
        return True
    log("  先把纏上來的野生寶可夢打倒（野生戰鬥中不能挑戰訓練家）")
    sw.release_companion(page)
    t0 = time.time()
    while time.time() - t0 < timeout:
        st = page.evaluate("""() => { const g = globalThis.__pwGame;
            return {tarung: !!g.tarung?.aktif, tanding: !!g.tanding, dialog: !!g.dialog?.terbuka}; }""")
        if not st["tarung"] or st["tanding"]:
            return not st["tarung"] or st["tanding"]
        if st["dialog"]:
            page.evaluate(JS_TALK)
        sl = page.evaluate(JS_SLOTS) or {}
        if (sl.get("best") or {}).get("slot"):
            page.keyboard.press(f"Digit{sl['best']['slot']}")
        time.sleep(SKILL_INTERVAL)
    return not page.evaluate("() => !!globalThis.__pwGame.tarung?.aktif")


def approach_npc(page, log, npc_id: str | None, dismiss, pos0: tuple | None = None) -> bool:
    """走到 NPC 旁邊、面向牠、跟牠說話。沒有 idCerita 的 NPC 用座標 pos0 找。"""
    pos = page.evaluate(JS_NPC_POS, npc_id) if npc_id else (list(pos0) if pos0 else None)
    # 剛接任務時劇情 NPC（例：牧場的火箭隊）要等遊戲同步才出現，2026-12-07 一到地圖就判定走不到
    for _ in range(8):
        if pos or not npc_id:
            break
        time.sleep(1)
        pos = page.evaluate(JS_NPC_POS, npc_id)
    if not pos:
        return False
    nx, ny = pos
    sides = [(nx, ny + 1), (nx - 1, ny), (nx + 1, ny), (nx, ny - 1)]
    # 訓練家：要站在他原本面向的那一側才會開打（另一側空地不夠時只會說「這裡太窄」）→ 那一格排第一
    arah = page.evaluate("(id) => (globalThis.__pwGame.npc || []).find(x => x.idCerita === id)?.arahAsal || null", npc_id) \
        if npc_id else None
    VEC = {"atas": (0, -1), "bawah": (0, 1), "kiri": (-1, 0), "kanan": (1, 0)}
    if arah in VEC:
        front = (nx + VEC[arah][0], ny + VEC[arah][1])
        sides = [front] + [t for t in sides if t != front]

    # NPC 帶著的寶可夢（g.pokemonNpc）站的格子走不上去，尋路卻當成空地：2026-12-09 阿四前面那格站著六尾，
    # 一直往那格走、3 分鐘逾時。站得上去的格子排前面
    def free_first(sd):
        ok = page.evaluate("""(s) => { const g = globalThis.__pwGame;
            return s.map(([x, y]) => { try { return !!g.bisaDilewati(x, y, null); } catch (e) { return true; } }); }""", sd)
        # 尋路會挑最近的一格，被占住的格子留在清單裡還是會被選到 → 有空的就只給空的
        return [t for t, o in zip(sd, ok) if o] or sd
    if arah in VEC and not page.evaluate("([x, y]) => { try { return !!globalThis.__pwGame.bisaDilewati(x, y, null); } "
                                         "catch (e) { return true; } }", list(sides[0])):
        arah = None  # 正面那格被占住：不要先硬走那一格
    sides = sides[:1] + free_first(sides[1:]) if arah in VEC else free_first(sides)
    r = "blocked"
    for _ in range(3):  # NPC 會走動：走到緊鄰的格子，到了再確認還在旁邊
        # 先試正面那一格（走得到就站那裡），不行再讓尋路選最近的一格
        r = rs._walk_map(page, sides[:1], None, dismiss) if arah in VEC else "blocked"
        if r != "arrived":
            r = rs._walk_map(page, sides, None, dismiss)
        if r != "arrived":
            break
        s = rs._state(page)
        cur = (page.evaluate(JS_NPC_POS, npc_id) if npc_id else None) or [nx, ny]
        if abs(cur[0] - s["x"]) + abs(cur[1] - s["y"]) == 1:
            break
        nx, ny = cur
        sides = free_first([(nx, ny + 1), (nx - 1, ny), (nx + 1, ny), (nx, ny - 1)])
        r = "moved"
    if r != "arrived":
        # 櫃台後面的 NPC：隔著櫃台（下面兩格）也能說話
        r2 = rs._walk_map(page, [(nx, ny + 2)], None, dismiss)
        if r2 == "arrived" and page.evaluate("([x, y]) => !!globalThis.__pwGame.peta.objekDi?.('konter', x, y)", [nx, ny + 1]):
            r = "arrived"
    if r != "arrived":
        # 記下原因：NPC 位置、四周每一格是牆／水／有人，以及從目前位置找不找得到路
        diag = page.evaluate("""([sides, nx, ny]) => { const g = globalThis.__pwGame, P = g.peta, p = g.pemain;
            return {pos: [p.x, p.y], npc: [nx, ny], sisi: sides.map(([x, y]) => [x, y,
                P.dinding?.(x, y) ? '牆' : P.air?.(x, y) ? '水' : g.npc.some(n => n.x === x && n.y === y) ? '人' : '空',
                !!g.jalurKe(p, x, y, 5000)])}; }""", [sides, nx, ny])
        log(f"  走不到 {npc_id or (nx, ny)} 旁邊（{r}）：{diag}")
        return False
    s = rs._state(page)
    pos = (page.evaluate(JS_NPC_POS, npc_id) if npc_id else None) or pos
    dx, dy = pos[0] - s["x"], pos[1] - s["y"]
    d = (int(dx / abs(dx)) if dx else 0, 0) if abs(dx) >= abs(dy) else (0, int(dy / abs(dy)) if dy else 0)
    # 訓練家：野生戰鬥中說話只會聊天、不會開打，先把野生寶可夢解決
    if page.evaluate("(id) => !!(globalThis.__pwGame.npc || []).find(x => x.idCerita === id)?.petarung", npc_id) \
            if npc_id else True:
        clear_wild_battle(page, log)
    if d in KEY_TO:
        page.keyboard.down(KEY_TO[d])
        time.sleep(0.08)
        page.keyboard.up(KEY_TO[d])
        time.sleep(0.3)
    page.evaluate(JS_INTERACT)
    time.sleep(0.8)
    return True


def challenge_blocker(page, log) -> str:
    """目前地圖上還沒打過的訓練家（最近的）：打得贏（有夠格的寶可夢）就派牠、走過去說話開打。
    回傳 'fight'（開打了）、'weak'（打不贏；plan 存在 LAST_WEAK）、'none'（沒有訓練家／走不到）。"""
    import return_spot as _rs
    import shiny_watch as sw
    obj = page.evaluate(JS_OBJ) or {}
    s = _rs._state(page)
    # 說了話卻沒開打的（例：道館館主「先打贏我的徒弟」）這一輪先跳過，改挑下一個
    cands = sorted((t for t in (obj.get("pelatih") or []) if (t.get("id"), t["x"], t["y"]) not in NO_FIGHT),
                   key=lambda t: abs(t["x"] - s["x"]) + abs(t["y"] - s["y"]))
    for t in cands:
        # 四天王／冠軍：回聯盟大廳的護士免費又不會重來，每一位都滿血再打
        # （2026-12-06 打完蘭斯沒回復就挑戰青綠，兩隻帶傷上場，3 分鐘就輸了）
        if str(t.get("id") or "").startswith("liga_"):
            tim = s.get("tim") or []
            hurt = [m for m in tim if m["hp"] < m["maks"] * LIGA_FULL]
            if hurt:
                log(f"  挑戰 {t['nama']} 前先回聯盟大廳補滿（{len(hurt)} 隻沒滿血）")
                return "heal"
        plan = plan_fight(page, t["lawan"])
        if plan.get("heal"):
            log(f"  {t['nama']}（最高 Lv{t['lvMaks']}）：夠格的寶可夢血量不夠，先回寶可夢中心")
            return "heal"
        if not plan["pick"]:
            log(f"  {t['nama']}（最高 Lv{t['lvMaks']}）還打不贏")
            LAST_WEAK.update(plan=plan, lv=t["lvMaks"], nama=t["nama"])
            return "weak"
        switch_active(page, plan["pick"]["i"])
        log(f"  挑戰 {t['nama']}（最高 Lv{t['lvMaks']}），派 {plan['pick']['nama']} Lv{plan['pick']['lv']}")
        if approach_npc(page, log, t.get("id"), sw.dismiss_dialogs, (t["x"], t["y"])):
            time.sleep(1.0)
            if page.evaluate(JS_BATTLE):
                return "fight"  # 開打了；對戰由下一輪的 on_battle 處理
            talk_through(page)
            time.sleep(0.5)
            if page.evaluate(JS_BATTLE):
                return "fight"
            log(f"  跟 {t['nama']} 說話了，但沒有開打，先挑別人")
            NO_FIGHT.add((t.get("id"), t["x"], t["y"]))
            return "talk"
    return "none"


LAST_WEAK: dict = {}
NO_FIGHT: set = set()   # 這一輪說了話沒開打的訓練家（打贏任何一場就清空，重新判斷）


def heal_now(page, log, dismiss) -> bool:
    """走到最近的寶可夢中心回復（劇情途中血量不夠時），之後劇情迴圈會自己走回任務地圖。"""
    log("  去寶可夢中心回復，再回來繼續")
    if not rs.travel(page, log, dismiss, "@pc"):
        log("  走不到寶可夢中心")
        return False
    r = page.evaluate(rs.JS_HEAL)
    time.sleep(1)
    dismiss(page)
    log(f"  在 {rs._state(page)['peta']} 回復：{r}")
    return True


def _train_weak(page, log, set_auto, dismiss, screenshot) -> str:
    """challenge_blocker 判定打不贏：練屬性評分×等級最高的那隻。"""
    t = (LAST_WEAK.get("plan") or {}).get("train")
    if t:
        log(f"  先練 {t['nama']} Lv{t['lv']}（要練到 Lv{LAST_WEAK['lv'] + LV_GAP}）")
        go_train(page, log, set_auto, dismiss, screenshot, t["nama"])
    return "train"


def obj_foes(obj: dict) -> tuple[list, str]:
    """任務的對手隊伍：道館／聯盟、或任務 NPC 是還沒打過的訓練家。"""
    if obj.get("gym"):
        return obj["gym"].get("lawan") or [], obj["gym"]["nama"]
    n = obj.get("npcAda")
    if n and n["petarung"] and not n["kalah"]:
        return n.get("lawan") or [], n["nama"]
    return [], ""


def need_training(obj: dict) -> tuple[int, str] | None:
    """對手最高等級（道館／聯盟、或任務 NPC 是訓練家），主力寶可夢比牠高不到 LV_GAP 級就回傳 (對手等級, 說明)。"""
    cands = []
    if obj.get("gym"):
        cands.append((obj["gym"]["lvMaks"], f"{obj['gym']['nama']}"))
    n = obj.get("npcAda")
    if n and n["petarung"] and not n["kalah"] and n["lvMaks"]:
        cands.append((n["lvMaks"], n["nama"]))
    for lv, who in sorted(cands, reverse=True):
        if obj["lvUtama"] - lv < LV_GAP:
            return lv, who
    return None


def go_train(page, log, set_auto, dismiss, screenshot, utama: str) -> None:
    import train_plan
    rows = train_plan.rank(page, utama)
    if rows and not rows[0].get("sustain"):
        # 要練的那隻沒有吸取／回復招式（使用者定的）：改由會吸取的出戰，牠在後排拿學習裝置的 50% 經驗
        alt = train_plan.rank(page)
        if alt and alt[0].get("sustain"):
            holds = page.evaluate("""(n) => { const g = globalThis.__pwGame;
                const m = g.tim.find(x => x && (x.nama === n || g.data.spesies(x.dex)?.nama === n));
                return m ? m.pegang === 'exp_share' : null; }""", utama)
            log(f"  {utama} 沒有吸取／回復招式，改由 {alt[0]['nama']} 出戰練等，{utama} 在後排拿學習裝置的經驗"
                + ("" if holds else "（⚠ 牠沒有拿學習裝置，拿不到經驗）"))
            rows = alt
    if rows:
        train_plan.go(page, log, set_auto, dismiss, screenshot, rows[0])


def run(page, log, set_auto, dismiss, screenshot, steps: int) -> str:
    set_auto(page, False)
    flag = {"latih": False, "kalah": False}

    def on_battle(pg) -> bool:
        """走路途中被訓練家搭話：換上屬性最有利的寶可夢打完；沒有夠格的（差不到 LV_GAP 級）就之後去練等。"""
        st = pg.evaluate(JS_BATTLE)
        if not st:
            return False
        plan = plan_fight(pg, st["npcTim"])
        if plan["pick"]:
            if plan["pick"]["i"] != st["aktif"] and switch_active(pg, plan["pick"]["i"]):
                log(f"  出戰換成 {plan['pick']['nama']} Lv{plan['pick']['lv']}（屬性最有利）")
        elif plan["train"]:
            t = plan["train"]
            log(f"  ⚠ {st['npc']} 最高 Lv{st['npcLvMaks']}，沒有夠格的寶可夢（已經開打，先打完），之後練 {t['nama']}")
            flag["latih"] = t["nama"]
            if t["hp"] > 0:
                switch_active(pg, t["i"])
        r = fight(pg, log)
        log(f"  對戰結果：{'贏了' if r == 'menang' else '輸了'}")
        flag["kalah"] = flag["kalah"] or r == "kalah"
        if r == "menang":
            NO_FIGHT.clear()  # 打贏了（例：徒弟都打完），之前不肯打的（館主）重新挑戰
        # 記住擋路的訓練家：輸了就記下他的隊伍（下次出發前先檢查），贏了就刪掉
        blocks = load_blocks()
        if r == "kalah" and st.get("npcId"):
            blocks[st["npcId"]] = {"nama": st["npc"], "peta": st.get("peta"), "lawan": st["npcTim"]}
        else:
            blocks.pop(st.get("npcId"), None)
        save_blocks(blocks)
        return True

    rs.BATTLE_HOOK = on_battle
    try:
        return _run(page, log, set_auto, dismiss, screenshot, steps, flag, on_battle)
    finally:
        rs.BATTLE_HOOK = None


JS_QUEST_MON = """() => { const g = globalThis.__pwGame, p = g.pemain;
    const n = (g.spawn?.daftar || []).find(m => m.questW2 && m.mon && m.mon.hp > 0 && !m.ditangkap && !m.milik);
    if (!n) return null;
    globalThis.__pwCand = [n];
    return {idx: 0, nama: n.nama, dex: n.dex, lv: n.mon.level ?? n.level, x: n.x, y: n.y,
            jarak: Math.abs(n.x - p.x) + Math.abs(n.y - p.y), leadLv: g.tim?.[g.aktif]?.level ?? 0}; }"""


# 打倒過的訓練家數（存檔的 dikalahkan）：數量增加就是有進展
JS_KALAH_N = """() => { const d = globalThis.__pwGame.dikalahkan;
    return d instanceof Set || d instanceof Map ? d.size : Array.isArray(d) ? d.length : Object.keys(d || {}).length; }"""


def _run(page, log, set_auto, dismiss, screenshot, steps, flag, on_battle) -> str:
    last_key, tries = None, 0
    kalah_n = page.evaluate(JS_KALAH_N)
    for _ in range(steps):
        talk_through(page)
        on_battle(page)
        if flag["kalah"]:
            return "kalah"
        # 有打倒新的訓練家就算有進展（例：村合作社大樓裡一個一個打，中間來回寶可夢中心），重新計算嘗試次數
        n = page.evaluate(JS_KALAH_N)
        if n > kalah_n:
            kalah_n, tries = n, 0
        if flag["latih"]:
            log(f"  遇到的訓練家沒有夠格的寶可夢能打 → 先去練 {flag['latih']}")
            go_train(page, log, set_auto, dismiss, screenshot, flag["latih"])
            return "train"
        obj = page.evaluate(JS_OBJ)
        if not obj:
            log("劇情：目前沒有任務指示")
            return "selesai"
        # 劇情要抓的寶可夢（例：「在河道收服暴走的驚角鹿」，遊戲 cerita_r2.js 的 munculkanAmuk：野生物件帶 questW2）：
        # 被打倒會跑掉、幾秒後在原地附近重新出現，一定要抓到。用閃光監測的捕捉流程：麻痺粉＋普通攻擊削到一半血再丟好球
        qm = page.evaluate(JS_QUEST_MON)
        if qm:
            import shiny_watch as sw
            log(f"  劇情要抓的寶可夢：{qm['nama']} Lv{qm['lv']}（距離 {qm['jarak']} 格）")
            r = sw.handle_target(page, qm, False, kind="quest", lead_lv=qm["leadLv"], auto_after=False)
            log(f"  捕捉結果：{r}")
            time.sleep(2)
            continue
        # 支線任務「收集 0/3 銳利鳥嘴 從貓頭夜鷹身上，夜晚」：在任務地圖開 Auto 打掉落物，閃光監測會把練等地
        # 固定在任務地圖、收集進度寫進紀錄；收集夠了任務會換成「把道具交給 NPC」，再跑一次就會去交
        import train_plan
        f = train_plan.farm(page)
        if f and (obj["teks"] == f["teks"] or f["nama"] in obj["teks"]
                  or (f.get("jenis") == "cerita" and obj["peta"] == f["peta"])):
            log(f"劇情：{obj['teks']}（{f['nama']} {f['ada']}/{f['jumlah']}）")
            if f["waktuOk"] and f.get("jenis") == "item" and f.get("dex") \
                    and hunt_item(page, log, set_auto, dismiss, f):
                tries = 0
                time.sleep(2)
                continue
            if f["waktuOk"]:
                # 找不到目標、時間到：照舊在任務地圖開 Auto，監測會固定練等地
                train_plan.go_farm(page, log, set_auto, dismiss, screenshot, f)
            else:
                log(f"  目標只在{'晚上' if f['perlu'] == 'malam' else '白天'}出現，還要約 {f['sisaMenit']} 分鐘；"
                    "先去最佳練等地，時段到了閃光監測會自動換到任務地圖")
                go_train(page, log, set_auto, dismiss, screenshot, obj.get("utama", ""))
            return "farm"
        key =(obj["teks"], obj["peta"], obj["x"], obj["y"], obj["npc"])
        tries = tries + 1 if key == last_key else 1
        last_key = key
        if tries > STEP_TRIES:
            log(f"  同一個任務試了 {STEP_TRIES} 次都沒有進展，停下：{obj['teks']}")
            return "stuck"
        log(f"劇情：{obj['teks']}（目標 {obj['judul']}{'、NPC ' + obj['npc'] if obj['npc'] else ''}）")
        if page.evaluate(JS_ABRA, False) is not None:
            if abra_teleport(page, log, set_auto, dismiss):
                tries = 0
                continue
            return "stuck"
        foes, who = obj_foes(obj)
        # 之前輸過的擋路訓練家（例如紫苑鎮往狩獵地帶出口前的地痞）：沒有能打贏的就先練等
        for bid, blk in load_blocks().items():
            bplan = plan_fight(page, blk["lawan"])
            if bplan.get("heal") and obj["here"] != obj["peta"]:
                if heal_now(page, log, dismiss):
                    break
            if bplan["train"]:
                t = bplan["train"]
                blv = max(f["lv"] for f in blk["lawan"])
                log(f"  擋路的 {blk['nama']}（{blk.get('peta')}，最高 Lv{blv}）還打不贏 → 先練 {t['nama']} Lv{t['lv']}"
                    f"（要練到 Lv{blv + LV_GAP}）")
                go_train(page, log, set_auto, dismiss, screenshot, t["nama"])
                return "train"
        if foes:
            plan = plan_fight(page, foes)
            lv = max(f["lv"] for f in foes)
            if plan.get("heal"):
                if heal_now(page, log, dismiss):
                    # 回中心回復不算「沒有進展」：路上被訓練家攔下打完、血又不夠時會一直回中心，
                    # 算進去的話 3 次就被當成卡住（2026-12-04 往村合作社大樓找夏伯）。步數上限仍然擋得住無限循環
                    tries = max(0, tries - 1)
                    continue
            if plan["train"]:
                t = plan["train"]
                log(f"  {who} 最高 Lv{lv}，沒有屬性合適又高 {LV_GAP} 級以上的寶可夢 → 先練 {t['nama']} Lv{t['lv']}"
                    f"（要練到 Lv{lv + LV_GAP}）")
                go_train(page, log, set_auto, dismiss, screenshot, t["nama"])
                return "train"
            if plan["pick"] and switch_active(page, plan["pick"]["i"]):
                log(f"  對 {who}（最高 Lv{lv}）派 {plan['pick']['nama']} Lv{plan['pick']['lv']}（屬性評分 {plan['pick']['skor']}）")
        # 道館／聯盟任務：任務目標是道館門口（在外面的地圖）。人已經在道館裡時，依序挑戰裡面的訓練家
        # （館主要先打贏徒弟），不要再往外走
        gym_peta = (obj.get("gym") or {}).get("peta")
        in_gym = obj["here"] == gym_peta or (isinstance(gym_peta, list) and obj["here"] in gym_peta)
        # 道館就在野外地圖上（小茜的牧場在向陽原野）：任務指向一格、沒有 NPC、那格旁邊也沒有訓練家
        # （例：「幫大奶罐採集 5 束草」指向草叢，站上去就採到）→ 照座標走，不要當成在道館裡等劇情
        # （2026-12-08 因此 stuck）。館主站在目標格附近（「在南邊的場地挑戰松葉」指向館主前面 2 格、
        # 玩家要站的位置，2026-12-09 被當成採集類任務，走過去就 stuck）時照樣當成道館，去挑戰館主
        def _near_obj(p, r):
            return abs(p["x"] - obj["x"]) + abs(p["y"] - obj["y"]) <= r
        if (in_gym and obj["here"] == obj["peta"] and obj["x"] is not None and not obj["npc"]
                and not any(_near_obj(p, 1) or (str(p.get("id") or "").startswith("gym_") and _near_obj(p, 3))
                            for p in obj.get("pelatih") or [])):
            in_gym = False
            gym_peta = None
        # 支線任務要調查的地點（石碑等）：走到旁邊按調查
        if (obj["here"] == obj["peta"] and obj["x"] is not None and not obj["npc"]
                and page.evaluate(JS_SQ_PERIKSA, [obj["x"], obj["y"]])):
            if inspect_quest_point(page, log, dismiss, obj["x"], obj["y"]):
                tries = 0
                time.sleep(1)
                continue
            return "blocked"
        # 任務要打倒的野生寶可夢（「趕走躁動的寶可夢」）：在任務地圖上就去打
        if obj["here"] == obj["peta"] and obj["x"] is not None and not obj["npc"] and not obj.get("keluarDekat"):
            r = defeat_quest_wild(page, log, dismiss)
            if r == "menang":
                tries = 0
                time.sleep(2)
                continue
            if r == "heal":
                if heal_now(page, log, dismiss):
                    tries = max(0, tries - 1)
                    continue
                return "stuck"
        if in_gym:
            c = challenge_blocker(page, log)
            if c == "fight":
                tries = 0
                continue
            if c == "heal" and heal_now(page, log, dismiss):
                tries = 0
                continue
            if c == "talk":
                tries = max(0, tries - 1)  # 換下一個訓練家不算卡住
                continue
            if c == "weak":
                return _train_weak(page, log, set_auto, dismiss, screenshot)
            # 聯盟：四天王一人一間（balai_liga_1～4 → 冠軍室），這間打完就往下一間走
            if isinstance(gym_peta, list) and obj["here"] in gym_peta:
                k = gym_peta.index(obj["here"])
                if obj.get("ligaTahap", 0) <= k:
                    # 這一輪還沒打倒這間的成員（剛進房間 NPC 還沒出現）：下一間的門是鎖的，等一下再看
                    log(f"  這間的成員還沒出現（聯盟進度 {obj.get('ligaTahap', 0)}），等一下")
                    time.sleep(3)
                    continue
                if k + 1 < len(gym_peta):
                    log(f"  這間沒有還沒打過的對手了，往下一間（{gym_peta[k + 1]}）")
                    if rs.travel(page, log, dismiss, gym_peta[k + 1]):
                        tries = 0
                        continue
                    log(f"  走不進下一間（{gym_peta[k + 1]}）")
                    return "blocked"
            # 打贏館主後的劇情動畫（例：娜姿送凱西）要等畫面都關掉才會播，任務才會換：先等一下再看
            log("  道館裡沒有還沒打過的訓練家了，但任務沒有變；等劇情動畫")
            dismiss(page)
            talk_through(page)
            time.sleep(4)
            continue
        if isinstance(gym_peta, list) and gym_peta:
            # 聯盟任務、人在外面：任務目標是聯盟大廳的樓梯 (4,1)，走上去地圖會換成第一間，
            # 走路函式會當成走不到（2026-12-06 因此 blocked）→ 直接把第一間當目的地
            if rs.travel(page, log, dismiss, gym_peta[0]):
                continue
            log(f"  走不進聯盟第一間（{gym_peta[0]}）")
            return "blocked"
        if isinstance(gym_peta, str) and gym_peta:
            # 道館任務、人不在道館裡：直接把道館當目的地（任務目標只是門口那一格，站上去不會自己進門）
            if rs.travel(page, log, dismiss, gym_peta):
                continue
        if obj.get("keluarDekat") and obj["here"] == obj["keluarDekat"]:
            # 已經穿過任務座標旁的門，任務箭頭卻沒換（珊瑚洞窟 B1F「進入底下的基地」：進了基地，任務還指著門口；
            # 下一個支線的 NPC 頭上有「!」站在基地裡）→ 找這張地圖上頭上有「!」的 NPC 說話接任務
            q = page.evaluate(JS_NPC_SERU)
            if q:
                log(f"  穿過門了但任務沒換：找頭上有「!」的 {q['nama']} ({q['x']},{q['y']}) 說話")
                if approach_npc(page, log, q.get("id"), dismiss, (q["x"], q["y"])):
                    time.sleep(2)
                    continue
        if obj["here"] != obj["peta"]:
            if not rs.travel(page, log, dismiss, obj["peta"]):
                # 路上可能站著擋路的訓練家（關卡守衛：要主動跟他說話才會開打，他站的格子擋住出口）
                c = challenge_blocker(page, log)
                if c == "fight":
                    continue
                if c == "heal" and heal_now(page, log, dismiss):
                    tries = max(0, tries - 1)
                    continue
                if c == "weak":
                    return _train_weak(page, log, set_auto, dismiss, screenshot)
                log("  走不到任務地圖（可能要坐船或需要特殊道具）")
                return "blocked"
            continue
        if obj["npc"]:
            if not approach_npc(page, log, obj["npc"], dismiss):
                return "blocked"
        elif obj["x"] is not None and obj.get("keluarDekat"):
            # 任務座標在出口旁邊（「穿過西邊的缺口前往峽谷道路」）：直接走出去，到了任務就會換
            log(f"  任務地點在往 {obj['keluarDekat']} 的出口旁邊，穿過去")
            if not rs.travel(page, log, dismiss, obj["keluarDekat"]):
                log(f"  走不過往 {obj['keluarDekat']} 的出口")
                return "blocked"
        elif obj["x"] is not None and (obj.get("titik") or {}).get("keluar") and (obj.get("titik") or {}).get("ke"):
            # 任務地點是一扇門（例：「到紅蓮火山調查夏伯」指向紅蓮道館的門）：走上去就會換地圖，
            # 直接把門後面的地圖當目的地（不然換了地圖會被當成走不到）
            if not rs.travel(page, log, dismiss, obj["titik"]["ke"]):
                log(f"  走不進任務地點的門（{obj['titik']['ke']}）")
                return "blocked"
        elif obj["x"] is not None and any(abs(p["x"] - obj["x"]) + abs(p["y"] - obj["y"]) <= 1
                                          for p in obj.get("pelatih") or []):
            # 任務地點站著還沒打過的訓練家（例：「在蔚藍岔路打倒火箭隊」指向 rocket_0 站的那一格）：
            # 跟他說話開打，不要走到他站的格子（2026-12-07 每次等 3 分鐘逾時）
            p = min(obj["pelatih"], key=lambda p: abs(p["x"] - obj["x"]) + abs(p["y"] - obj["y"]))
            # 開打前跟其他對手一樣：血不夠先回中心、沒人夠格先練等、派屬性最合適的
            # （2026-12-07 連打 4 個火箭隊中間沒回復，第 4 個輸了）
            plan = plan_fight(page, p["lawan"])
            # 出戰的血夠還不行：對手有好幾隻時要換人接著打，全隊血量（合計）低於 70% 就先回中心
            tim_hp = page.evaluate("""() => { const t = globalThis.__pwGame.tim.filter(Boolean);
                return t.reduce((s, m) => s + Math.max(0, m.hp), 0) / Math.max(1, t.reduce((s, m) => s + (m.stat?.hp || 1), 0)); }""")
            if tim_hp < 0.7:
                log(f"  全隊血量剩 {tim_hp:.0%}，挑戰 {p['nama']} 前先回寶可夢中心")
                plan["heal"] = True
            if plan.get("heal") and heal_now(page, log, dismiss):
                tries = max(0, tries - 1)
                continue
            if plan["train"]:
                t = plan["train"]
                log(f"  {p['nama']} 最高 Lv{p['lvMaks']}，沒有屬性合適又高 {LV_GAP} 級以上的寶可夢 → 先練 "
                    f"{t['nama']} Lv{t['lv']}（要練到 Lv{p['lvMaks'] + LV_GAP}）")
                go_train(page, log, set_auto, dismiss, screenshot, t["nama"])
                return "train"
            if plan["pick"] and switch_active(page, plan["pick"]["i"]):
                log(f"  派 {plan['pick']['nama']} Lv{plan['pick']['lv']}（屬性評分 {plan['pick']['skor']}）")
            log(f"  任務地點站著訓練家 {p['nama']}（最高 Lv{p['lvMaks']}），去挑戰")
            if not approach_npc(page, log, p["id"], dismiss, (p["x"], p["y"])):
                return "blocked"
        elif obj["x"] is not None:
            r = rs._walk_map(page, [(obj["x"], obj["y"])], None, dismiss)
            if r != "arrived":
                r = rs._walk_map(page, rs._near(obj["x"], obj["y"], 1), None, dismiss)
            if r != "arrived":
                log(f"  走不到任務地點 ({obj['x']},{obj['y']})：{r}")
                return "blocked"
        else:
            # 任務只寫地圖（例：「追著地痞幫到狩獵地帶」）：劇情要打的訓練家是動態出現在這張地圖上的 → 依序挑戰
            c = challenge_blocker(page, log)
            if c == "fight":
                tries = 0  # 打訓練家算有進展
                continue
            if c == "heal" and heal_now(page, log, dismiss):
                tries = 0
                continue
            if c == "talk":
                continue  # 沒開打：算一次嘗試（STEP_TRIES 次後停下）
            if c == "weak":
                return _train_weak(page, log, set_auto, dismiss, screenshot)
            # 劇情動畫（瞬間移動、夢境等）播完任務才會換，剛讀到的可能是舊任務：等一下再看，連續 STEP_TRIES 次才算卡住
            log("  任務沒有地點或 NPC，這張地圖上也沒有還沒打過的訓練家；等劇情動畫再看一次")
            dismiss(page)
            talk_through(page)
            time.sleep(4)
            continue
        time.sleep(1.0)
    return "selesai"


def main() -> None:
    ap = argparse.ArgumentParser(description="照遊戲任務指示推進劇情")
    ap.add_argument("--go", action="store_true", help="推進劇情")
    ap.add_argument("--steps", type=int, default=15)
    # 使用者同意這一次不照等級差規則時才用（例：2026-12-10 城都冠軍阿渡 Lv145，主力 Lv150 但屬性合適的白海獅只有 Lv146）
    ap.add_argument("--gap", type=int, default=None, help=f"這次的等級差門檻（預設 {LV_GAP}，使用者定的規則）")
    args = ap.parse_args()
    if args.gap is not None:
        globals()["LV_GAP"] = args.gap
    from playwright.sync_api import sync_playwright
    import shiny_watch as sw
    p = sync_playwright().start()
    try:
        b = p.chromium.connect_over_cdp(sw.CDP_URL)
        ctx = b.contexts[0]
        page = next(pg for pg in ctx.pages if "pokewonder" in pg.url)
        if not sw.grab_game(ctx, page):
            print(json.dumps({"hasil": "error", "pesan": "拿不到遊戲物件"}, ensure_ascii=False))
            return
        if page.evaluate("() => !!globalThis.__pwGame.layarJudul?.terbuka || !globalThis.__pwGame.tim?.length"):
            print(json.dumps({"hasil": "error", "pesan": "遊戲沒有登入（在標題畫面）"}, ensure_ascii=False))
            return
        obj = page.evaluate(JS_OBJ)
        foes, who = obj_foes(obj) if obj else ([], "")
        plan = plan_fight(page, foes) if foes else None
        blocks = {bid: {**b, "rencana": plan_fight(page, b["lawan"])} for bid, b in load_blocks().items()}
        for b in blocks.values():
            b["rencana"].pop("rows", None)
        if plan:
            plan.pop("rows", None)
        print(json.dumps({"tujuan": obj, "lawanTugas": who or None, "rencana": plan, "penghalang": blocks},
                         ensure_ascii=False, indent=1))
        if args.go:
            # 已經有別的腳本或監測正在走路（回中心、買東西、換練等地）：等它做完，最多 10 分鐘
            t0 = time.time()
            while sw.script_busy() and time.time() - t0 < 600:
                time.sleep(3)
            if sw.script_busy():
                print(json.dumps({"hasil": "error", "pesan": "已經有其他腳本在執行（script.lock）"}, ensure_ascii=False))
                return
            with sw.script_lock():  # 監測暫停回中心／買東西／開 Auto，避免兩個程式搶著操作
                r = _go(page, sw, args.steps)
            print(json.dumps({"hasil": r}, ensure_ascii=False))
    finally:
        p.stop()  # 只斷線，不關瀏覽器


def _go(page, sw, steps: int) -> str:
    r = run(page, sw.log, sw.set_auto, sw.dismiss_dialogs, sw.screenshot, steps)
    if r in ("blocked", "stuck"):
        # 主線進行不下去：不要停在原地，用 poke-wonder 的練等（最佳練等地＋出戰寶可夢）先練等
        sw.log(f"  劇情進行不下去（{r}），改去練等")
        o = page.evaluate(JS_OBJ) or {}
        go_train(page, sw.log, sw.set_auto, sw.dismiss_dialogs, sw.screenshot, o.get("utama", ""))
    elif r not in ("train", "farm"):
        sw.set_auto(page, True)  # 停下來就開 Auto，監測會照常運作
    return r


if __name__ == "__main__":
    main()
