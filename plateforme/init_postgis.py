"""
Initialisation du schéma PostGIS et import des données GeoJSON dans la base `vente`.
Exécutable en CLI (`python init_postgis.py`) ou importé au démarrage du serveur.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from werkzeug.security import check_password_hash, generate_password_hash

from db_config import get_conn

SOURCE_DIR = Path(os.environ.get("EVS_DATA_DIR", str(Path(__file__).resolve().parent.parent)))


def parse_tarif(tarif_str: str | None) -> tuple[int, int, int, str]:
    """Extrait (min_fcfa, max_fcfa, mid_fcfa, libelle_normalise) depuis une chaîne tarifaire."""
    if not tarif_str:
        return 0, 0, 0, "Non défini"
    nums = [int(n) for n in re.findall(r"\d+", str(tarif_str))]
    if not nums:
        return 0, 0, 0, str(tarif_str)
    tmin, tmax = nums[0], nums[-1]
    tmid = round((tmin + tmax) / 2)
    label = (
        f"{tmin:,} FCFA".replace(",", " ")
        if tmin == tmax
        else f"{tmin:,} à {tmax:,} FCFA".replace(",", " ")
    )
    return tmin, tmax, tmid, label


def normalize_route_props(props: dict[str, Any]) -> dict[str, str]:
    """Normalise les libellés hétérogènes du réseau routier."""
    cls = str(props.get("CLASS_DTGC") or "Autre").strip()
    if cls == "Regionale":
        cls = "Régionale"
    elif cls == "Departementale":
        cls = "Départementale"

    rev = str(props.get("REVET") or "Inconnu").strip()
    if rev in ("NonBitume", "Non Bitume"):
        rev = "Non bitumé"
    elif rev == "Bitume":
        rev = "Bitumé"

    imp = str(props.get("Importance") or "Autre").strip()
    if imp == "Autroute":
        imp = "Autoroute"
    elif imp == "Route_principale":
        imp = "Route principale"
    elif imp == "Route_secondaire":
        imp = "Route secondaire"

    return {"class_dtgc": cls, "revet": rev, "importance": imp}


def _sanitize_geometry_dict(geom: dict[str, Any] | None) -> dict[str, Any] | None:
    """Supprime les anneaux/segments dégénérés avant l'insertion PostGIS."""
    if not geom or not geom.get("coordinates"):
        return None
    gtype = geom.get("type")
    coords = geom["coordinates"]
    if gtype == "LineString":
        return geom if len(coords) >= 2 else None
    if gtype == "MultiLineString":
        lines = [ln for ln in coords if len(ln) >= 2]
        return {"type": "MultiLineString", "coordinates": lines} if lines else None
    if gtype == "Polygon":
        rings = [rg for rg in coords if len(rg) >= 4]
        return {"type": "Polygon", "coordinates": rings} if rings else None
    if gtype == "MultiPolygon":
        polys = []
        for poly in coords:
            rings = [rg for rg in poly if len(rg) >= 4]
            if rings:
                polys.append(rings)
        return {"type": "MultiPolygon", "coordinates": polys} if polys else None
    return geom


DDL_STATEMENTS = """
CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS site_evs (
    id SERIAL PRIMARY KEY,
    ext_id TEXT,
    name TEXT NOT NULL,
    x DOUBLE PRECISION,
    y DOUBLE PRECISION,
    geom geometry(Point, 32628) NOT NULL
);

CREATE TABLE IF NOT EXISTS zones_tarifaires (
    id SERIAL PRIMARY KEY,
    zone_id INTEGER,
    zones TEXT NOT NULL,
    tarif_base TEXT,
    tarif_min INTEGER,
    tarif_max INTEGER,
    tarif_mid INTEGER,
    tarif_label TEXT,
    geom geometry(MultiPolygon, 32628) NOT NULL
);

CREATE TABLE IF NOT EXISTS concentration_spatiale (
    id SERIAL PRIMARY KEY,
    dn INTEGER,
    degre TEXT NOT NULL,
    geom geometry(MultiPolygon, 32628) NOT NULL
);

CREATE TABLE IF NOT EXISTS limites_regionales (
    id SERIAL PRIMARY KEY,
    reg TEXT,
    cod_reg TEXT,
    nom_reg TEXT NOT NULL,
    sup_reg DOUBLE PRECISION,
    geom geometry(MultiPolygon, 32628) NOT NULL
);

CREATE TABLE IF NOT EXISTS limites_departementales (
    id SERIAL PRIMARY KEY,
    reg TEXT,
    dept TEXT NOT NULL,
    cod_reg TEXT,
    cod_dept TEXT,
    sup_dept DOUBLE PRECISION,
    geom geometry(MultiPolygon, 32628) NOT NULL
);

CREATE TABLE IF NOT EXISTS chefs_lieux (
    id SERIAL PRIMARY KEY,
    reg TEXT NOT NULL,
    cod_reg TEXT,
    orig_fid INTEGER,
    geom geometry(Point, 32628) NOT NULL
);

CREATE TABLE IF NOT EXISTS routes (
    id SERIAL PRIMARY KEY,
    pays TEXT,
    nom TEXT,
    class_dtgc TEXT,
    revet TEXT,
    importance TEXT,
    niveau2468 TEXT,
    source TEXT,
    length_km DOUBLE PRECISION,
    geom geometry(MultiLineString, 32628) NOT NULL
);

CREATE TABLE IF NOT EXISTS points_livraison (
    id SERIAL PRIMARY KEY,
    localite TEXT NOT NULL,
    commune TEXT,
    departemen TEXT,
    region TEXT,
    milieu TEXT,
    x_coord DOUBLE PRECISION,
    y_coord DOUBLE PRECISION,
    distance TEXT,
    tarif_t TEXT,
    tarif_min INTEGER,
    tarif_max INTEGER,
    tarif_mid INTEGER,
    tarif_label TEXT,
    geom geometry(Point, 32628) NOT NULL
);

CREATE TABLE IF NOT EXISTS ventes_livraisons (
    id SERIAL PRIMARY KEY,
    numero_fiche TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    client_nom TEXT NOT NULL,
    client_contact TEXT,
    produit TEXT,
    tonnage DOUBLE PRECISION NOT NULL,
    point_id INTEGER REFERENCES points_livraison(id) ON DELETE SET NULL,
    localite TEXT,
    region TEXT,
    departement TEXT,
    zone_tarifaire TEXT,
    dist_evs_km DOUBLE PRECISION,
    tarif_unitaire_min INTEGER,
    tarif_unitaire_max INTEGER,
    cout_total_min BIGINT,
    cout_total_max BIGINT,
    prix_chauffeur BIGINT,
    chauffeur_nom TEXT,
    chauffeur_prenom TEXT,
    chauffeur_tel TEXT,
    chauffeur_plaque TEXT,
    pesage_entree DOUBLE PRECISION,
    pesage_sortie DOUBLE PRECISION,
    date_chargement TEXT,
    heure_entree TEXT,
    heure_sortie TEXT,
    statut TEXT NOT NULL DEFAULT 'Devis',
    notes TEXT,
    geom geometry(Point, 32628)
);

ALTER TABLE ventes_livraisons ADD COLUMN IF NOT EXISTS numero_fiche TEXT;
ALTER TABLE ventes_livraisons ADD COLUMN IF NOT EXISTS client_contact TEXT;
ALTER TABLE ventes_livraisons ADD COLUMN IF NOT EXISTS prix_chauffeur BIGINT;
ALTER TABLE ventes_livraisons ADD COLUMN IF NOT EXISTS chauffeur_nom TEXT;
ALTER TABLE ventes_livraisons ADD COLUMN IF NOT EXISTS chauffeur_prenom TEXT;
ALTER TABLE ventes_livraisons ADD COLUMN IF NOT EXISTS chauffeur_tel TEXT;
ALTER TABLE ventes_livraisons ADD COLUMN IF NOT EXISTS chauffeur_plaque TEXT;
ALTER TABLE ventes_livraisons ADD COLUMN IF NOT EXISTS pesage_entree DOUBLE PRECISION;
ALTER TABLE ventes_livraisons ADD COLUMN IF NOT EXISTS pesage_sortie DOUBLE PRECISION;
ALTER TABLE ventes_livraisons ADD COLUMN IF NOT EXISTS date_chargement TEXT;
ALTER TABLE ventes_livraisons ADD COLUMN IF NOT EXISTS heure_entree TEXT;
ALTER TABLE ventes_livraisons ADD COLUMN IF NOT EXISTS heure_sortie TEXT;
UPDATE ventes_livraisons SET numero_fiche = 'EVS-LIV-' || LPAD(id::text, 4, '0') WHERE numero_fiche IS NULL;

CREATE TABLE IF NOT EXISTS utilisateurs (
    id SERIAL PRIMARY KEY,
    email TEXT UNIQUE NOT NULL,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'transport_manager',
    password_hash TEXT NOT NULL,
    password_plain TEXT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_login TIMESTAMPTZ
);
ALTER TABLE utilisateurs ADD COLUMN IF NOT EXISTS password_plain TEXT;

CREATE TABLE IF NOT EXISTS audit_logs (
    id SERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    actor_id INTEGER,
    actor_name TEXT NOT NULL,
    actor_email TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    action TEXT NOT NULL,
    entity_type TEXT NOT NULL,
    entity_id TEXT,
    entity_label TEXT,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    ip_address TEXT
);

CREATE INDEX IF NOT EXISTS idx_audit_created ON audit_logs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_logs (action);
CREATE INDEX IF NOT EXISTS idx_audit_entity ON audit_logs (entity_type);

CREATE INDEX IF NOT EXISTS idx_site_evs_geom ON site_evs USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_zones_geom ON zones_tarifaires USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_conc_geom ON concentration_spatiale USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_reg_geom ON limites_regionales USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_dept_geom ON limites_departementales USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_chefs_geom ON chefs_lieux USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_routes_geom ON routes USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_points_geom ON points_livraison USING GIST (geom);
CREATE INDEX IF NOT EXISTS idx_ventes_geom ON ventes_livraisons USING GIST (geom);
"""


def _table_count(cur: Any, table: str) -> int:
    cur.execute(f"SELECT COUNT(*) FROM {table};")
    return int(cur.fetchone()[0])


def import_points_livraison(cur: Any, source_dir: Path, force: bool = False) -> int:
    """Importe (ou réinitialise) la table points_livraison depuis Points_de_livraison.geojson."""
    if force:
        cur.execute("TRUNCATE TABLE points_livraison RESTART IDENTITY CASCADE;")
    elif _table_count(cur, "points_livraison") > 0:
        return _table_count(cur, "points_livraison")

    with open(source_dir / "Points_de_livraison.geojson", "r", encoding="utf-8") as fp:
        data = json.load(fp)

    for ft in data.get("features", []):
        p = ft["properties"]
        c = ft["geometry"]["coordinates"]
        x, y = float(c[0]), float(c[1])
        tmin, tmax, tmid, tlabel = parse_tarif(p.get("Tarif_T"))
        cur.execute(
            """
            INSERT INTO points_livraison
                (localite, commune, departemen, region, milieu, x_coord, y_coord,
                 distance, tarif_t, tarif_min, tarif_max, tarif_mid, tarif_label, geom)
            VALUES
                (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                 ST_SetSRID(ST_MakePoint(%s, %s), 32628));
            """,
            (
                p.get("LOCALITE"),
                p.get("COMMUNE"),
                p.get("DEPARTEMEN"),
                p.get("REGION"),
                p.get("MILIEU"),
                x,
                y,
                p.get("Distance"),
                p.get("Tarif_T"),
                tmin,
                tmax,
                tmid,
                tlabel,
                x,
                y,
            ),
        )
    return len(data.get("features", []))


def ensure_postgis_initialized(source_dir: Path = SOURCE_DIR, force: bool = False) -> dict[str, int]:
    """Crée les tables PostGIS et importe toutes les couches GeoJSON si nécessaire."""
    counts: dict[str, int] = {}
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(987654321);")
            cur.execute(DDL_STATEMENTS)

            # 1. Site EVS
            if force:
                cur.execute("TRUNCATE TABLE site_evs RESTART IDENTITY;")
            if _table_count(cur, "site_evs") == 0:
                with open(source_dir / "Site_EVS.geojson", "r", encoding="utf-8") as fp:
                    d = json.load(fp)
                for ft in d["features"]:
                    p = ft["properties"]
                    c = ft["geometry"]["coordinates"]
                    x, y = float(c[0]), float(c[1])
                    cur.execute(
                        """
                        INSERT INTO site_evs (ext_id, name, x, y, geom)
                        VALUES (%s, %s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 32628));
                        """,
                        (str(p.get("id", "1")), p.get("Name", "Site EVS"), x, y, x, y),
                    )
            counts["site_evs"] = _table_count(cur, "site_evs")

            # 2. Zones tarifaires
            if force:
                cur.execute("TRUNCATE TABLE zones_tarifaires RESTART IDENTITY;")
            if _table_count(cur, "zones_tarifaires") == 0:
                with open(source_dir / "Zones_tarifaires.geojson", "r", encoding="utf-8") as fp:
                    d = json.load(fp)
                for ft in d["features"]:
                    cg = _sanitize_geometry_dict(ft.get("geometry"))
                    if not cg:
                        continue
                    p = ft["properties"]
                    tmin, tmax, tmid, tlabel = parse_tarif(p.get("Tarif_base"))
                    zid = int(p["id"]) if str(p.get("id", "")).isdigit() else None
                    cur.execute(
                        """
                        INSERT INTO zones_tarifaires
                            (zone_id, zones, tarif_base, tarif_min, tarif_max, tarif_mid, tarif_label, geom)
                        VALUES
                            (%s, %s, %s, %s, %s, %s, %s,
                             ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 32628))));
                        """,
                        (zid, p.get("Zones"), p.get("Tarif_base"), tmin, tmax, tmid, tlabel, json.dumps(cg)),
                    )
            counts["zones_tarifaires"] = _table_count(cur, "zones_tarifaires")

            # 3. Concentration spatiale 20 km
            if force:
                cur.execute("TRUNCATE TABLE concentration_spatiale RESTART IDENTITY;")
            if _table_count(cur, "concentration_spatiale") == 0:
                with open(source_dir / "Concentration_spatiale_20km.geojson", "r", encoding="utf-8") as fp:
                    d = json.load(fp)
                for ft in d["features"]:
                    cg = _sanitize_geometry_dict(ft.get("geometry"))
                    if not cg:
                        continue
                    p = ft["properties"]
                    cur.execute(
                        """
                        INSERT INTO concentration_spatiale (dn, degre, geom)
                        VALUES (%s, %s, ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 32628))));
                        """,
                        (p.get("DN"), p.get("Degré"), json.dumps(cg)),
                    )
            counts["concentration_spatiale"] = _table_count(cur, "concentration_spatiale")

            # 4. Limites régionales
            if force:
                cur.execute("TRUNCATE TABLE limites_regionales RESTART IDENTITY;")
            if _table_count(cur, "limites_regionales") == 0:
                with open(source_dir / "Limite_regionale.geojson", "r", encoding="utf-8") as fp:
                    d = json.load(fp)
                for ft in d["features"]:
                    cg = _sanitize_geometry_dict(ft.get("geometry"))
                    if not cg:
                        continue
                    p = ft["properties"]
                    cur.execute(
                        """
                        INSERT INTO limites_regionales (reg, cod_reg, nom_reg, sup_reg, geom)
                        VALUES (%s, %s, %s, %s, ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 32628))));
                        """,
                        (p.get("REG"), p.get("COD_REG"), p.get("Nom_REG"), p.get("Sup_REG"), json.dumps(cg)),
                    )
            counts["limites_regionales"] = _table_count(cur, "limites_regionales")

            # 5. Limites départementales
            if force:
                cur.execute("TRUNCATE TABLE limites_departementales RESTART IDENTITY;")
            if _table_count(cur, "limites_departementales") == 0:
                with open(source_dir / "Limite_departementale.geojson", "r", encoding="utf-8") as fp:
                    d = json.load(fp)
                for ft in d["features"]:
                    cg = _sanitize_geometry_dict(ft.get("geometry"))
                    if not cg:
                        continue
                    p = ft["properties"]
                    cur.execute(
                        """
                        INSERT INTO limites_departementales (reg, dept, cod_reg, cod_dept, sup_dept, geom)
                        VALUES (%s, %s, %s, %s, %s, ST_Multi(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 32628))));
                        """,
                        (p.get("REG"), p.get("DEPT"), p.get("COD_REG"), p.get("COD_DEPT"), p.get("SUP_DEPT"), json.dumps(cg)),
                    )
            counts["limites_departementales"] = _table_count(cur, "limites_departementales")

            # 6. Chefs-lieux de région
            if force:
                cur.execute("TRUNCATE TABLE chefs_lieux RESTART IDENTITY;")
            if _table_count(cur, "chefs_lieux") == 0:
                with open(source_dir / "Chef_lieux_region.geojson", "r", encoding="utf-8") as fp:
                    d = json.load(fp)
                for ft in d["features"]:
                    p = ft["properties"]
                    c = ft["geometry"]["coordinates"]
                    cur.execute(
                        """
                        INSERT INTO chefs_lieux (reg, cod_reg, orig_fid, geom)
                        VALUES (%s, %s, %s, ST_SetSRID(ST_MakePoint(%s, %s), 32628));
                        """,
                        (p.get("REG"), p.get("COD_REG"), p.get("ORIG_FID"), float(c[0]), float(c[1])),
                    )
            counts["chefs_lieux"] = _table_count(cur, "chefs_lieux")

            # 7. Routes
            if force:
                cur.execute("TRUNCATE TABLE routes RESTART IDENTITY;")
            if _table_count(cur, "routes") == 0:
                with open(source_dir / "Routes.geojson", "r", encoding="utf-8") as fp:
                    d = json.load(fp)
                for ft in d["features"]:
                    cg = _sanitize_geometry_dict(ft.get("geometry"))
                    if not cg:
                        continue
                    p = ft["properties"]
                    norm = normalize_route_props(p)
                    cur.execute(
                        """
                        INSERT INTO routes (pays, nom, class_dtgc, revet, importance, niveau2468, source, length_km, geom)
                        SELECT %s, %s, %s, %s, %s, %s, %s,
                               ROUND((ST_Length(g) / 1000.0)::numeric, 2)::double precision, g
                        FROM (SELECT ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%s), 32628)) AS g) sub;
                        """,
                        (
                            p.get("Pays"),
                            p.get("Nom"),
                            norm["class_dtgc"],
                            norm["revet"],
                            norm["importance"],
                            str(p.get("Niveau2468") or ""),
                            p.get("Source"),
                            json.dumps(cg),
                        ),
                    )
            counts["routes"] = _table_count(cur, "routes")

            # 8. Points de livraison
            counts["points_livraison"] = import_points_livraison(cur, source_dir, force=force)
            counts["ventes_livraisons"] = _table_count(cur, "ventes_livraisons")

            # 9. Comptes utilisateurs domaine Transport + SuperAdmin
            cur.execute("DELETE FROM utilisateurs WHERE email = 'rse@elephantvert.sn' AND role = 'rse_manager';")
            default_users = [
                ("admin@elephantvert.sn", "Directeur Système EVS", "super_admin", "Admin@EVS2026!"),
                ("transport@elephantvert.sn", "Responsable Transport EVS", "transport_manager", "Transport@EVS2026!"),
                ("finance@elephantvert.sn", "Responsable Finance EVS", "finance", "Finance@EVS2026!"),
                ("directeur.transport@elephantvert.sn", "Directeur Général (Transport)", "directeur", "DirecteurTr@EVS2026!"),
            ]
            for email, full_name, role, raw_pwd in default_users:
                cur.execute(
                    """
                    INSERT INTO utilisateurs (email, full_name, role, password_hash, password_plain, is_active)
                    VALUES (%s, %s, %s, %s, %s, TRUE)
                    ON CONFLICT (email) DO NOTHING;
                    """,
                    (email, full_name, role, generate_password_hash(raw_pwd), raw_pwd),
                )
                cur.execute(
                    "SELECT id, password_hash, password_plain FROM utilisateurs WHERE LOWER(email) = %s;",
                    (email.lower(),),
                )
                row = cur.fetchone()
                if row and not row[2] and check_password_hash(row[1], raw_pwd):
                    cur.execute("UPDATE utilisateurs SET password_plain = %s WHERE id = %s;", (raw_pwd, row[0]))
            counts["utilisateurs"] = _table_count(cur, "utilisateurs")

    return counts


if __name__ == "__main__":
    import time

    t0 = time.time()
    summary = ensure_postgis_initialized(force=True)
    print(f"Import PostGIS terminé en {time.time() - t0:.2f}s :")
    for tbl, cnt in summary.items():
        print(f"  - {tbl}: {cnt} ligne(s)")
