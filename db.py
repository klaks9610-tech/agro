# -*- coding: utf-8 -*-
"""db.py - база данных SQLite: пользователи и поля с реальными границами."""
import json
import math
import sqlite3
import bcrypt
from shapely.geometry import shape
from pyproj import Geod

DB_PATH = "data/agro.db"
GEOD = Geod(ellps="WGS84")   # для точного расчёта площади по координатам


def conn():
    c = sqlite3.connect(DB_PATH)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    """Создаёт таблицы. Безопасно вызывать при каждом запуске."""
    with conn() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            pw_hash BLOB NOT NULL,
            role TEXT NOT NULL DEFAULT 'user')""")
        c.execute("""CREATE TABLE IF NOT EXISTS fields(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            owner_id INTEGER NOT NULL REFERENCES users(id),
            name TEXT NOT NULL,
            crop TEXT NOT NULL,
            yield_t_ha REAL NOT NULL DEFAULT 0,
            geometry TEXT NOT NULL,
            area_ha REAL NOT NULL,
            moisture REAL)""")
        # для старых баз: добавляем колонку влажности, если её ещё нет
        cols = [r[1] for r in c.execute("PRAGMA table_info(fields)")]
        if "moisture" not in cols:
            c.execute("ALTER TABLE fields ADD COLUMN moisture REAL")


# ---------- пользователи ----------
def create_user(username, password, role="user"):
    h = bcrypt.hashpw(password.encode(), bcrypt.gensalt())
    with conn() as c:
        c.execute("INSERT INTO users(username,pw_hash,role) VALUES(?,?,?)",
                  (username.strip(), h, role))


def check_login(username, password):
    """Возвращает пользователя (dict) или None, если логин/пароль неверны."""
    with conn() as c:
        row = c.execute("SELECT * FROM users WHERE username=?",
                        (username.strip(),)).fetchone()
    if row and bcrypt.checkpw(password.encode(), row["pw_hash"]):
        return dict(row)
    return None


def users_count():
    with conn() as c:
        return c.execute("SELECT COUNT(*) FROM users").fetchone()[0]


# ---------- поля ----------
def polygon_area_ha(geom):
    """Площадь полигона GeoJSON в гектарах (координаты в градусах lon/lat)."""
    poly = shape(geom)
    area_m2, _ = GEOD.geometry_area_perimeter(poly)
    return abs(area_m2) / 10_000


def add_field(owner_id, name, crop, yield_t_ha, geom, moisture=None):
    area = polygon_area_ha(geom)
    with conn() as c:
        c.execute("""INSERT INTO fields(owner_id,name,crop,yield_t_ha,geometry,area_ha,moisture)
                     VALUES(?,?,?,?,?,?,?)""",
                  (owner_id, name, crop, yield_t_ha, json.dumps(geom), area, moisture))


def import_geojson(owner_id, geojson_text):
    """Импорт FeatureCollection. В properties: name, crop, yield и (по желанию) moisture."""
    data = json.loads(geojson_text)
    n = 0
    for f in data.get("features", []):
        g = f["geometry"]
        if g["type"] not in ("Polygon", "MultiPolygon"):
            continue
        p = f.get("properties", {})
        m = p.get("moisture")
        add_field(owner_id, p.get("name", f"Поле {n+1}"), p.get("crop", "Не указано"),
                  float(p.get("yield", 0)), g, float(m) if m not in (None, "") else None)
        n += 1
    return n


def get_fields(owner_id):
    with conn() as c:
        rows = c.execute("SELECT * FROM fields WHERE owner_id=?", (owner_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["geometry"] = json.loads(d["geometry"])
        out.append(d)
    return out


def delete_field(owner_id, field_id):
    with conn() as c:
        c.execute("DELETE FROM fields WHERE id=? AND owner_id=?", (field_id, owner_id))


def set_moisture(owner_id, field_id, value):
    """Записывает влажность почвы (в процентах) для поля."""
    with conn() as c:
        c.execute("UPDATE fields SET moisture=? WHERE id=? AND owner_id=?",
                  (value, field_id, owner_id))


def add_rect_field(owner_id, name, crop, yield_t_ha, area_ha, moisture=None):
    """Добавляет поле-прямоугольник заданной площади рядом с уже существующими."""
    pts = []
    for f in get_fields(owner_id):
        g = f["geometry"]
        pts += g["coordinates"][0] if g["type"] == "Polygon" else g["coordinates"][0][0]
    if pts:
        lons = [p[0] for p in pts]
        lats = [p[1] for p in pts]
        lon_min, lon_max, lat_min, lat_max = min(lons), max(lons), min(lats), max(lats)
    else:
        lon_min = lon_max = 64.0          # первое поле ставим около Новонежинки
        lat_min = lat_max = 52.5
    kx = 111_320 * math.cos(math.radians(lat_min))   # метров в градусе долготы
    ky = 110_540                                     # метров в градусе широты
    area_m2 = area_ha * 10_000
    w = math.sqrt(1.5 * area_m2)                     # ширина (м), форма 3:2
    h = area_m2 / w                                  # длина (м)
    dlon, dlat, gap = w / kx, h / ky, 0.003
    if not pts:
        x0, y0 = lon_min, lat_min
    elif (lon_max - lon_min) > 2.5 * max(lat_max - lat_min, 0.005):
        x0, y0 = lon_min, lat_min - gap - dlat       # новый ряд ниже
    else:
        x0, y0 = lon_max + gap, lat_min              # правее остальных
    poly = {"type": "Polygon", "coordinates": [[[x0, y0], [x0 + dlon, y0],
            [x0 + dlon, y0 + dlat], [x0, y0 + dlat], [x0, y0]]]}
    a1 = polygon_area_ha(poly)                       # поправка: площадь по эллипсоиду точно как введена
    if a1 > 0:
        poly = _scale_geom(poly, math.sqrt(area_ha / a1))
    add_field(owner_id, name, crop, yield_t_ha, poly, moisture)


def _scale_geom(geom, k):
    """Растягивает контур в k раз вокруг его левого нижнего угла."""
    pts = []

    def collect(c):
        if c and isinstance(c[0], (int, float)):
            pts.append(c)
        else:
            for x in c:
                collect(x)

    def scale(c):
        if c and isinstance(c[0], (int, float)):
            return [ax + (c[0] - ax) * k, ay + (c[1] - ay) * k]
        return [scale(x) for x in c]

    collect(geom["coordinates"])
    ax = min(p[0] for p in pts)
    ay = min(p[1] for p in pts)
    return {"type": geom["type"], "coordinates": scale(geom["coordinates"])}


def update_field(owner_id, field_id, name, crop, yield_t_ha, moisture, area_ha=None):
    """Меняет данные поля. Если задана новая площадь, контур растягивается под неё."""
    with conn() as c:
        row = c.execute("SELECT geometry, area_ha FROM fields WHERE id=? AND owner_id=?",
                        (field_id, owner_id)).fetchone()
        if row is None:
            return
        geom = json.loads(row["geometry"])
        area = row["area_ha"]
        if area_ha and area > 0 and abs(area_ha - area) / area > 0.002:
            geom = _scale_geom(geom, math.sqrt(area_ha / area))
            area = polygon_area_ha(geom)
        c.execute("""UPDATE fields SET name=?, crop=?, yield_t_ha=?, moisture=?,
                     geometry=?, area_ha=? WHERE id=? AND owner_id=?""",
                  (name, crop, yield_t_ha, moisture, json.dumps(geom), area,
                   field_id, owner_id))
