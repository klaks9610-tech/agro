# -*- coding: utf-8 -*-
"""app.py - АгроКарта 3D Pro: вход, база SQLite, ввод своих данных, 3D-карта, сравнение, калькулятор."""
import pandas as pd
import plotly.graph_objects as go
import streamlit as st
import db

st.set_page_config(page_title="АгроКарта 3D Pro", layout="wide")
db.init_db()

COLORS = {"Пшеница": "#e2c552", "Кукуруза": "#7fb83f", "Подсолнечник": "#f5a623",
          "Ячмень": "#c9b26a", "Рапс": "#d9e04a", "Пар": "#8d6e63", "Луг": "#a5cf6a"}
CROPS = list(COLORS.keys())
NON_SOWN = ("Пар", "Луг")          # не входят в посевную площадь


# ======================= ВХОД =======================
def login_screen():
    st.title("АгроКарта 3D Pro")
    if db.users_count() == 0:
        st.info("Пользователей ещё нет. Создайте первую учётную запись администратора.")
        with st.form("first"):
            u = st.text_input("Логин")
            p = st.text_input("Пароль (не короче 8 символов)", type="password")
            if st.form_submit_button("Создать"):
                if not u.strip() or len(p) < 8:
                    st.error("Введите логин и пароль не короче 8 символов.")
                else:
                    db.create_user(u, p, "admin")
                    st.success("Готово. Теперь войдите.")
                    st.rerun()
        return
    with st.form("login"):
        u = st.text_input("Логин")
        p = st.text_input("Пароль", type="password")
        if st.form_submit_button("Войти"):
            user = db.check_login(u, p)
            if user:
                st.session_state["user"] = user
                st.rerun()
            else:
                st.error("Неверный логин или пароль.")


if "user" not in st.session_state:
    login_screen()
    st.stop()

user = st.session_state["user"]

# ======================= БОКОВАЯ ПАНЕЛЬ =======================
st.sidebar.title("АгроКарта 3D Pro")
st.sidebar.caption(f"Вы вошли как: {user['username']}")
if st.sidebar.button("Выйти"):
    del st.session_state["user"]
    st.rerun()

if user["role"] == "admin":
    with st.sidebar.expander("Добавить пользователя"):
        with st.form("newuser", clear_on_submit=True):
            nu = st.text_input("Логин")
            npw = st.text_input("Пароль", type="password")
            if st.form_submit_button("Создать"):
                try:
                    if len(npw) < 8 or not nu.strip():
                        st.error("Нужен логин и пароль от 8 символов.")
                    else:
                        db.create_user(nu, npw)
                        st.success("Пользователь создан.")
                except Exception:
                    st.error("Такой логин уже есть.")

with st.sidebar.expander("Импорт границ полей (GeoJSON)"):
    st.caption("В properties каждого поля: name, crop, yield (т/га), moisture (влажность, %).")
    up = st.file_uploader("Файл .geojson", type=["geojson", "json"])
    if up and st.button("Импортировать"):
        try:
            n = db.import_geojson(user["id"], up.read().decode("utf-8-sig"))
            st.success(f"Добавлено полей: {n}")
            st.rerun()
        except Exception as e:
            st.error(f"Не удалось прочитать файл: {e}")

layer = st.sidebar.radio("Слой карты", ["Культуры", "Влажность почвы"])
if layer == "Влажность почвы":
    st.sidebar.caption("Коричневый - сухо, голубой - средне, синий - влажно (шкала 10-60 %). Серый - данных нет.")
z_scale = st.sidebar.slider("Масштаб высоты", 1, 100, 30)

fields = db.get_fields(user["id"])
by_id = {f["id"]: f for f in fields}


# ======================= ВСПОМОГАТЕЛЬНОЕ =======================
def nf(x, d=0):
    """Число с пробелами между тысячами: 1 234 567."""
    return f"{x:,.{d}f}".replace(",", " ")


def show_table(df):
    """Простая таблица без pyarrow (работает и на старой Windows)."""
    st.markdown(df.to_html(index=False), unsafe_allow_html=True)


def fname(fid):
    return by_id[fid]["name"] if fid in by_id else str(fid)


def harvest_of(f):
    return f["area_ha"] * f["yield_t_ha"]


def moisture_color(m):
    """Влажность 10..60 % -> цвет от коричневого через светлый к синему."""
    if m is None:
        return "rgb(187,187,187)"
    t = max(0.0, min(1.0, (m - 10) / 50))
    lo, mid, hi = (166, 124, 82), (215, 210, 154), (42, 111, 209)
    a, b, u = (lo, mid, t * 2) if t < 0.5 else (mid, hi, t * 2 - 1)
    c = [int(a[i] + (b[i] - a[i]) * u) for i in range(3)]
    return f"rgb({c[0]},{c[1]},{c[2]})"


def color_for(f):
    if layer == "Влажность почвы":
        return moisture_color(f.get("moisture"))
    return COLORS.get(f["crop"], "#999999")


def moist_text(f):
    return "нет данных" if f.get("moisture") is None else f"{f['moisture']:.0f} %"


def outer_ring(f):
    ring = f["geometry"]["coordinates"]
    if f["geometry"]["type"] == "MultiPolygon":
        ring = ring[0]
    return ring[0][:-1]


# Общее начало координат для всех полей, чтобы столбики стояли каждый на своём месте
ALL = [pt for f in fields for pt in outer_ring(f)]
LON0 = min((p[0] for p in ALL), default=0)
LAT0 = min((p[1] for p in ALL), default=0)
KX = 111_320 * __import__("math").cos(__import__("math").radians(LAT0))
KY = 110_540


def prism(f):
    """Контур поля, выдавленный вверх. Высота = урожайность * масштаб."""
    pts = [((x - LON0) * KX, (y - LAT0) * KY) for x, y in outer_ring(f)]
    n = len(pts)
    h = max(f["yield_t_ha"], 0.15) * z_scale
    X = [p[0] for p in pts] * 2
    Y = [p[1] for p in pts] * 2
    Z = [0] * n + [h] * n
    I, J, K = [], [], []
    for a in range(1, n - 1):
        I += [n, 0]; J += [n + a, a + 1]; K += [n + a + 1, a]
    for a in range(n):
        b = (a + 1) % n
        I += [a, b]; J += [b, b + n]; K += [a + n, a + n]
    return go.Mesh3d(x=X, y=Y, z=Z, i=I, j=J, k=K, color=color_for(f), flatshading=True,
                     name=f["name"],
                     hovertemplate=f"<b>{f['name']}</b><br>{f['crop']}<br>"
                                   f"{f['area_ha']:.1f} га<br>{f['yield_t_ha']} т/га<br>"
                                   f"влажность: {moist_text(f)}<extra></extra>")


tab_map, tab_in, tab_cmp, tab_calc = st.tabs(["Карта", "Ввод данных", "Сравнение", "Калькулятор"])

# ======================= ВКЛАДКА: КАРТА =======================
with tab_map:
    if not fields:
        st.info("Пока нет ни одного поля. Откройте вкладку «Ввод данных» и добавьте поле или загрузите GeoJSON в боковой панели.")
    else:
        total = sum(f["area_ha"] for f in fields)
        sown = sum(f["area_ha"] for f in fields if f["crop"] not in NON_SOWN)
        harvest = sum(harvest_of(f) for f in fields)
        known = [f["moisture"] for f in fields if f.get("moisture") is not None]
        avg_m = f"{sum(known) / len(known):.0f} %" if known else "нет данных"
        m1, m2, m3, m4, m5 = st.columns(5)
        m1.metric("Полей", len(fields)); m2.metric("Всего земель, га", nf(total, 1))
        m3.metric("Посевная площадь, га", nf(sown, 1)); m4.metric("Валовый сбор, т", nf(harvest))
        m5.metric("Средняя влажность", avg_m)

        fig = go.Figure([prism(f) for f in fields])
        fig.update_layout(height=600, margin=dict(l=0, r=0, t=10, b=0), showlegend=False,
                          scene=dict(aspectmode="data", xaxis_title="X, м", yaxis_title="Y, м", zaxis_title=""))
        st.plotly_chart(fig, width="stretch")

        rows = [{"ID": f["id"], "Поле": f["name"], "Культура": f["crop"],
                 "Площадь, га": round(f["area_ha"], 1), "Урожайность, т/га": f["yield_t_ha"],
                 "Влажность, %": "нет данных" if f.get("moisture") is None else round(f["moisture"]),
                 "Сбор, т": round(harvest_of(f), 1)} for f in fields]
        df = pd.DataFrame(rows)
        st.subheader("Данные по полям")
        show_table(df)
        st.download_button("Скачать отчёт (CSV)", df.to_csv(index=False).encode("utf-8-sig"), "report.csv", "text/csv")

# ======================= ВКЛАДКА: ВВОД ДАННЫХ =======================
with tab_in:
    st.subheader("Добавить поле")
    st.caption("Поле появится на карте условным прямоугольником нужной площади. Настоящие границы можно загрузить через GeoJSON в боковой панели.")
    with st.form("add_field", clear_on_submit=True):
        c1, c2 = st.columns(2)
        new_name = c1.text_input("Название поля", value=f"Поле {len(fields) + 1}", key="add_name")
        new_crop = c2.selectbox("Культура", CROPS, key="add_crop")
        c3, c4, c5 = st.columns(3)
        new_area = c3.number_input("Площадь, га", 0.1, 100000.0, 50.0, 1.0, key="add_area")
        new_yield = c4.number_input("Урожайность, т/га", 0.0, 100.0, 3.0, 0.1, key="add_yield")
        new_moist = c5.number_input("Влажность почвы, %", 0.0, 100.0, 30.0, 0.5, key="add_moist")
        no_m = st.checkbox("Влажность неизвестна", key="add_nom")
        if st.form_submit_button("Добавить поле"):
            if not new_name.strip():
                st.error("Введите название поля.")
            else:
                db.add_rect_field(user["id"], new_name.strip(), new_crop, new_yield, new_area,
                                  None if no_m else new_moist)
                st.success("Поле добавлено.")
                st.rerun()

    if fields:
        st.subheader("Изменить данные поля")
        sel = st.selectbox("Выберите поле", [f["id"] for f in fields], format_func=fname, key="edit_sel")
        cur = by_id[sel]
        crops = CROPS if cur["crop"] in CROPS else CROPS + [cur["crop"]]
        with st.form(f"edit_{sel}"):
            c1, c2 = st.columns(2)
            e_name = c1.text_input("Название", value=cur["name"], key=f"e_name_{sel}")
            e_crop = c2.selectbox("Культура ", crops, index=crops.index(cur["crop"]), key=f"e_crop_{sel}")
            c3, c4, c5 = st.columns(3)
            e_area = c3.number_input("Площадь, га", 0.1, 100000.0, float(round(cur["area_ha"], 2)), 1.0, key=f"e_area_{sel}")
            e_yield = c4.number_input("Урожайность, т/га", 0.0, 100.0, float(cur["yield_t_ha"]), 0.1, key=f"e_yield_{sel}")
            e_moist = c5.number_input("Влажность почвы, %", 0.0, 100.0,
                                      float(cur["moisture"]) if cur.get("moisture") is not None else 30.0, 0.5,
                                      key=f"e_moist_{sel}")
            e_no = st.checkbox("Влажность неизвестна", value=cur.get("moisture") is None, key=f"e_no_{sel}")
            if st.form_submit_button("Сохранить изменения"):
                db.update_field(user["id"], sel, e_name.strip() or cur["name"], e_crop, e_yield,
                                None if e_no else e_moist, e_area)
                st.success("Сохранено.")
                st.rerun()

        with st.expander("Удалить поле"):
            del_id = st.selectbox("Поле для удаления", [f["id"] for f in fields], format_func=fname, key="del_field")
            if st.button("Удалить"):
                db.delete_field(user["id"], del_id)
                st.rerun()

# ======================= ВКЛАДКА: СРАВНЕНИЕ =======================
METRICS = {"Урожайность, т/га": lambda f: f["yield_t_ha"],
           "Площадь, га": lambda f: f["area_ha"],
           "Влажность, %": lambda f: f.get("moisture"),
           "Валовый сбор, т": harvest_of}

with tab_cmp:
    if len(fields) < 2:
        st.info("Для сравнения нужно хотя бы два поля. Добавьте их на вкладке «Ввод данных».")
    else:
        st.subheader("Сравнить поля")
        chosen = st.multiselect("Какие поля сравнивать", [f["id"] for f in fields],
                                default=[f["id"] for f in fields], format_func=fname)
        metric = st.selectbox("По какому показателю", list(METRICS.keys()))
        sel_f = [by_id[i] for i in chosen]
        vals = [(f, METRICS[metric](f)) for f in sel_f]
        vals = [(f, v) for f, v in vals if v is not None]
        if len(vals) < 1:
            st.warning("Нет данных для этого показателя у выбранных полей.")
        else:
            vals.sort(key=lambda t: t[1], reverse=True)
            best = vals[0][1]
            bar = go.Figure(go.Bar(x=[f["name"] for f, _ in vals], y=[v for _, v in vals],
                                   marker_color=[COLORS.get(f["crop"], "#999999") for f, _ in vals],
                                   text=[nf(v, 1) for _, v in vals], textposition="outside"))
            bar.update_layout(height=380, margin=dict(l=0, r=0, t=20, b=0), yaxis_title=metric)
            st.plotly_chart(bar, width="stretch")
            cmp_rows = []
            for f, v in vals:
                diff = "лучшее" if v == best else (f"{(v - best) / best * 100:.0f} %" if best else "")
                cmp_rows.append({"Поле": f["name"], "Культура": f["crop"], metric: round(v, 2),
                                 "Отличие от лучшего": diff})
            show_table(pd.DataFrame(cmp_rows))
            if len(vals) >= 2:
                worst = vals[-1]
                st.write(f"Лучшее: {vals[0][0]['name']} ({nf(best, 1)}). Худшее: {worst[0]['name']} ({nf(worst[1], 1)}). "
                         f"Разница между ними: {nf(best - worst[1], 1)}.")

        st.subheader("Сравнить культуры")
        agg = {}
        for f in fields:
            a = agg.setdefault(f["crop"], {"area": 0.0, "harv": 0.0, "n": 0, "m_sum": 0.0, "m_area": 0.0})
            a["area"] += f["area_ha"]; a["harv"] += harvest_of(f); a["n"] += 1
            if f.get("moisture") is not None:
                a["m_sum"] += f["moisture"] * f["area_ha"]; a["m_area"] += f["area_ha"]
        crop_rows = [{"Культура": c, "Полей": a["n"], "Площадь, га": round(a["area"], 1),
                      "Средняя урожайность, т/га": round(a["harv"] / a["area"], 2),
                      "Валовый сбор, т": round(a["harv"], 1),
                      "Средняя влажность, %": round(a["m_sum"] / a["m_area"]) if a["m_area"] else "нет данных"}
                     for c, a in agg.items()]
        crop_rows.sort(key=lambda r: r["Средняя урожайность, т/га"], reverse=True)
        show_table(pd.DataFrame(crop_rows))
        yb = go.Figure(go.Bar(x=[r["Культура"] for r in crop_rows], y=[r["Средняя урожайность, т/га"] for r in crop_rows],
                              marker_color=[COLORS.get(r["Культура"], "#999999") for r in crop_rows]))
        yb.update_layout(height=320, margin=dict(l=0, r=0, t=20, b=0), yaxis_title="Средняя урожайность, т/га")
        st.plotly_chart(yb, width="stretch")

# ======================= ВКЛАДКА: КАЛЬКУЛЯТОР =======================
with tab_calc:
    st.subheader("Калькулятор урожая и прибыли")
    st.caption("Введите свои числа, валюту выбирайте любую, программа просто считает.")
    c1, c2 = st.columns(2)
    k_area = c1.number_input("Площадь, га", 0.0, 1000000.0, 100.0, 1.0, key="k_area")
    k_yield = c2.number_input("Урожайность, т/га", 0.0, 100.0, 3.0, 0.1, key="k_yield")
    c3, c4 = st.columns(2)
    k_price = c3.number_input("Цена за тонну", 0.0, 100000000.0, 100000.0, 1000.0, key="k_price")
    k_cost = c4.number_input("Затраты на 1 га", 0.0, 100000000.0, 150000.0, 1000.0, key="k_cost")

    k_harv = k_area * k_yield
    k_rev = k_harv * k_price
    k_exp = k_area * k_cost
    k_profit = k_rev - k_exp
    r1, r2, r3, r4 = st.columns(4)
    r1.metric("Валовый сбор, т", nf(k_harv, 1)); r2.metric("Выручка", nf(k_rev))
    r3.metric("Затраты", nf(k_exp)); r4.metric("Прибыль", nf(k_profit))
    if k_price > 0:
        st.write(f"Прибыль на 1 га: {nf(k_profit / k_area if k_area else 0)}. "
                 f"Чтобы выйти в ноль, нужна урожайность не ниже {k_cost / k_price:.2f} т/га.")

    st.subheader("По моим полям")
    if not fields:
        st.info("Добавьте поля, чтобы посчитать прибыль по каждому.")
    else:
        st.caption("Используются цена и затраты на 1 га из полей выше.")
        calc = []
        for f in fields:
            rev = harvest_of(f) * k_price
            exp = f["area_ha"] * k_cost
            calc.append({"Поле": f["name"], "Культура": f["crop"], "Площадь, га": round(f["area_ha"], 1),
                         "Сбор, т": round(harvest_of(f), 1), "Выручка": round(rev),
                         "Затраты": round(exp), "Прибыль": round(rev - exp)})
        calc.sort(key=lambda r: r["Прибыль"], reverse=True)
        calc.append({"Поле": "ИТОГО", "Культура": "", "Площадь, га": round(sum(r["Площадь, га"] for r in calc), 1),
                     "Сбор, т": round(sum(r["Сбор, т"] for r in calc), 1),
                     "Выручка": sum(r["Выручка"] for r in calc), "Затраты": sum(r["Затраты"] for r in calc),
                     "Прибыль": sum(r["Прибыль"] for r in calc)})
        show_table(pd.DataFrame(calc))
