"""
Moteur géospatial PostgreSQL / PostGIS pour la plateforme WebSIG EVS (base `vente`).
Toutes les couches spatiales et requêtes (projection EPSG:32628 -> EPSG:4326,
ST_Contains, index KNN <->, CRUD points_livraison, ventes_livraisons) s'appuient
directement sur PostGIS.
"""

from __future__ import annotations

import csv
import io
import json
from pathlib import Path
from typing import Any

from werkzeug.security import check_password_hash, generate_password_hash

from db_config import get_conn
from init_postgis import ensure_postgis_initialized, import_points_livraison, parse_tarif


class GeoPlatformEngine:
    """Moteur principal connecté à PostgreSQL / PostGIS (`vente`)."""

    STATIC_LAYER_QUERIES: dict[str, dict[str, Any]] = {
        "site_evs": {
            "sql": """
                SELECT ext_id AS id, name AS "Name", x AS "X", y AS "Y",
                       ST_AsGeoJSON(ST_Transform(geom, 4326), 6)::json AS geometry
                FROM site_evs
            """,
        },
        "zones_tarifaires": {
            "sql": """
                SELECT COALESCE(zone_id::text, id::text) AS id,
                       zones AS "Zones", tarif_base AS "Tarif_base",
                       tarif_min, tarif_max, tarif_mid, tarif_label,
                       ST_AsGeoJSON(ST_Transform(ST_SimplifyPreserveTopology(geom, 180), 4326), 5)::json AS geometry
                FROM zones_tarifaires
                ORDER BY COALESCE(zone_id, 999)
            """,
        },
        "concentration": {
            "sql": """
                SELECT dn AS "DN", degre AS "Degré",
                       ST_AsGeoJSON(ST_Transform(ST_SimplifyPreserveTopology(geom, 180), 4326), 5)::json AS geometry
                FROM concentration_spatiale
                ORDER BY dn
            """,
        },
        "limites_regionales": {
            "sql": """
                SELECT reg AS "REG", cod_reg AS "COD_REG", nom_reg AS "Nom_REG", sup_reg AS "Sup_REG",
                       ST_AsGeoJSON(ST_Transform(ST_SimplifyPreserveTopology(geom, 250), 4326), 5)::json AS geometry
                FROM limites_regionales
                ORDER BY nom_reg
            """,
        },
        "limites_departementales": {
            "sql": """
                SELECT reg AS "REG", dept AS "DEPT", cod_reg AS "COD_REG",
                       cod_dept AS "COD_DEPT", sup_dept AS "SUP_DEPT",
                       ST_AsGeoJSON(ST_Transform(ST_SimplifyPreserveTopology(geom, 180), 4326), 5)::json AS geometry
                FROM limites_departementales
                ORDER BY dept
            """,
        },
        "chefs_lieux": {
            "sql": """
                SELECT reg AS "REG", cod_reg AS "COD_REG", orig_fid AS "ORIG_FID",
                       ST_AsGeoJSON(ST_Transform(geom, 4326), 6)::json AS geometry
                FROM chefs_lieux
                ORDER BY reg
            """,
        },
        "routes": {
            "sql": """
                SELECT pays AS "Pays", nom AS "Nom", class_dtgc AS "CLASS_DTGC",
                       revet AS "REVET", importance AS "Importance",
                       niveau2468 AS "Niveau2468", source AS "Source", length_km,
                       ST_AsGeoJSON(ST_Transform(ST_SimplifyPreserveTopology(geom, 150), 4326), 5)::json AS geometry
                FROM routes
            """,
        },
    }

    def __init__(self, source_dir: Path, runtime_dir: Path) -> None:
        self.source_dir = Path(source_dir)
        self.runtime_dir = Path(runtime_dir)
        self.cache_dir = self.runtime_dir / "cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        ensure_postgis_initialized(self.source_dir, force=False)
        self.site_evs_utm, self.site_evs_wgs84 = self._load_site_evs()

    def _load_site_evs(self) -> tuple[tuple[float, float], tuple[float, float]]:
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT ST_X(geom), ST_Y(geom),
                           ROUND(ST_X(ST_Transform(geom, 4326))::numeric, 6)::double precision,
                           ROUND(ST_Y(ST_Transform(geom, 4326))::numeric, 6)::double precision
                    FROM site_evs
                    LIMIT 1;
                    """
                )
                row = cur.fetchone()
        if not row:
            return (313383.678, 1636012.599), (-16.733946, 14.791738)
        return (float(row[0]), float(row[1])), (float(row[2]), float(row[3]))

    def get_meta(self) -> dict[str, Any]:
        """Retourne les métadonnées de référence depuis PostgreSQL."""
        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT DISTINCT UPPER(nom_reg) AS reg FROM limites_regionales ORDER BY 1;")
                regions = [r["reg"] for r in cur.fetchall() if r["reg"]]

                cur.execute(
                    """
                    SELECT COALESCE(zone_id::text, id::text) AS id,
                           zones AS "Zones", tarif_base AS "Tarif_base"
                    FROM zones_tarifaires
                    ORDER BY COALESCE(zone_id, 999);
                    """
                )
                zones = [dict(r) for r in cur.fetchall()]

                cur.execute("SELECT DISTINCT distance FROM points_livraison WHERE distance IS NOT NULL ORDER BY 1;")
                distances = [r["distance"] for r in cur.fetchall()]

        return {
            "database": "PostgreSQL / PostGIS (vente)",
            "site_evs": {
                "lon": self.site_evs_wgs84[0],
                "lat": self.site_evs_wgs84[1],
                "utm_x": round(self.site_evs_utm[0], 3),
                "utm_y": round(self.site_evs_utm[1], 3),
            },
            "regions": regions,
            "zones_tarifaires": zones,
            "distances_points": distances,
            "milieux": ["RURAL", "URBAIN"],
        }

    def get_wgs84_layer(self, layer_name: str) -> dict[str, Any]:
        """Retourne une couche GeoJSON WGS84 générée par PostGIS (avec cache pour couches statiques)."""
        if layer_name == "points":
            return self.get_points_wgs84()
        if layer_name not in self.STATIC_LAYER_QUERIES:
            raise KeyError(f"Couche inconnue: {layer_name}")

        cache_path = self.cache_dir / f"pg_{layer_name}_wgs84.geojson"
        if cache_path.exists():
            with open(cache_path, "r", encoding="utf-8") as fp:
                return json.load(fp)

        sql = self.STATIC_LAYER_QUERIES[layer_name]["sql"]
        features = []
        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
                for row in cur.fetchall():
                    geom = row.pop("geometry")
                    features.append({"type": "Feature", "properties": dict(row), "geometry": geom})

        result = {"type": "FeatureCollection", "features": features}
        with open(cache_path, "w", encoding="utf-8") as fp:
            json.dump(result, fp, ensure_ascii=False)
        return result

    def get_points_wgs84(self) -> dict[str, Any]:
        """Retourne tous les points de livraison en temps réel depuis PostGIS."""
        sql = """
            SELECT p.id,
                   p.localite AS "LOCALITE",
                   p.commune AS "COMMUNE",
                   p.departemen AS "DEPARTEMEN",
                   p.region AS "REGION",
                   p.milieu AS "MILIEU",
                   ROUND(p.x_coord::numeric, 2)::double precision AS "X_COORD",
                   ROUND(p.y_coord::numeric, 2)::double precision AS "Y_COORD",
                   p.distance AS "Distance",
                   p.tarif_t AS "Tarif_T",
                   p.tarif_min,
                   p.tarif_max,
                   p.tarif_mid,
                   p.tarif_label,
                   ROUND(ST_X(ST_Transform(p.geom, 4326))::numeric, 6)::double precision AS lon,
                   ROUND(ST_Y(ST_Transform(p.geom, 4326))::numeric, 6)::double precision AS lat,
                   ROUND((ST_Distance(p.geom, s.geom) / 1000.0)::numeric, 2)::double precision AS dist_evs_km,
                   COALESCE(c.degre, 'Non classé') AS concentration,
                   COALESCE(c.dn, -1) AS concentration_dn
            FROM points_livraison p
            CROSS JOIN (SELECT geom FROM site_evs LIMIT 1) s
            LEFT JOIN LATERAL (
                SELECT degre, dn
                FROM concentration_spatiale c
                WHERE ST_Contains(c.geom, p.geom)
                LIMIT 1
            ) c ON TRUE
            ORDER BY p.id;
        """
        features = []
        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute(sql)
                for row in cur.fetchall():
                    props = dict(row)
                    features.append(
                        {
                            "type": "Feature",
                            "properties": props,
                            "geometry": {"type": "Point", "coordinates": [props["lon"], props["lat"]]},
                        }
                    )
        return {"type": "FeatureCollection", "features": features}

    def get_point_by_id(self, point_id: int) -> dict[str, Any]:
        """Retourne un point enrichi par son identifiant."""
        for ft in self.get_points_wgs84()["features"]:
            if int(ft["properties"]["id"]) == int(point_id):
                return ft["properties"]
        raise KeyError(f"Point #{point_id} introuvable")

    def reset_points_store(self) -> int:
        """Restaure les 98 points de livraison d'origine dans PostgreSQL."""
        with get_conn() as conn:
            with conn.cursor() as cur:
                return import_points_livraison(cur, self.source_dir, force=True)

    def _spatial_enrich_wgs84(self, cur: Any, lon: float, lat: float) -> dict[str, Any]:
        """Exécute les requêtes spatiales PostGIS autour d'une coordonnée WGS84."""
        cur.execute(
            """
            WITH pt AS (
                SELECT ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 32628) AS g
            )
            SELECT
                ROUND(ST_X(pt.g)::numeric, 2)::double precision AS utm_x,
                ROUND(ST_Y(pt.g)::numeric, 2)::double precision AS utm_y,
                ROUND((ST_Distance(pt.g, s.geom) / 1000.0)::numeric, 2)::double precision AS dist_evs_km,
                (SELECT nom_reg FROM limites_regionales r WHERE ST_Contains(r.geom, pt.g) LIMIT 1) AS region,
                (SELECT dept FROM limites_departementales d WHERE ST_Contains(d.geom, pt.g) LIMIT 1) AS departement,
                (SELECT degre FROM concentration_spatiale c WHERE ST_Contains(c.geom, pt.g) LIMIT 1) AS concentration,
                (SELECT json_build_object(
                    'zones', z.zones, 'tarif_base', z.tarif_base,
                    'tarif_min', z.tarif_min, 'tarif_max', z.tarif_max,
                    'tarif_mid', z.tarif_mid, 'tarif_label', z.tarif_label
                 )
                 FROM zones_tarifaires z
                 WHERE ST_Contains(z.geom, pt.g) OR ST_DWithin(z.geom, pt.g, 15000)
                 ORDER BY ST_Contains(z.geom, pt.g) DESC, ST_Distance(z.geom, pt.g) ASC
                 LIMIT 1) AS zone,
                (SELECT json_build_object(
                    'Nom', rt.nom, 'CLASS_DTGC', rt.class_dtgc,
                    'REVET', rt.revet, 'Importance', rt.importance,
                    'dist_km', ROUND((ST_Distance(rt.geom, pt.g) / 1000.0)::numeric, 2),
                    'closest_lon', ROUND(ST_X(ST_Transform(ST_ClosestPoint(rt.geom, pt.g), 4326))::numeric, 6),
                    'closest_lat', ROUND(ST_Y(ST_Transform(ST_ClosestPoint(rt.geom, pt.g), 4326))::numeric, 6)
                 )
                 FROM routes rt
                 ORDER BY rt.geom <-> pt.g
                 LIMIT 1) AS nearest_route
            FROM pt
            CROSS JOIN (SELECT geom FROM site_evs LIMIT 1) s;
            """,
            (lon, lat),
        )
        return dict(cur.fetchone())

    def simulate_delivery(
        self,
        lon: float | None = None,
        lat: float | None = None,
        point_id: int | None = None,
        tonnage: float = 1.0,
    ) -> dict[str, Any]:
        """Simule un devis de livraison via les requêtes spatiales PostGIS."""
        tonnage = max(0.1, float(tonnage))
        matched_point = None

        if point_id is not None:
            matched_point = self.get_point_by_id(int(point_id))
            lon = float(matched_point["lon"])
            lat = float(matched_point["lat"])

        if lon is None or lat is None:
            raise ValueError("Coordonnées (lon, lat) ou point_id requis")

        lon, lat = float(lon), float(lat)

        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                sp = self._spatial_enrich_wgs84(cur, lon, lat)
                cur.execute(
                    """
                    WITH pt AS (
                        SELECT ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 32628) AS g
                    )
                    SELECT p.id, p.localite, p.commune, p.region, p.tarif_label,
                           ROUND((ST_Distance(p.geom, pt.g) / 1000.0)::numeric, 2)::double precision AS distance_km
                    FROM points_livraison p, pt
                    ORDER BY p.geom <-> pt.g
                    LIMIT 3;
                    """,
                    (lon, lat),
                )
                nearest_pts = [dict(r) for r in cur.fetchall()]

        zone = sp.get("zone")
        if matched_point is not None:
            tmin = matched_point["tarif_min"]
            tmax = matched_point["tarif_max"]
            tmid = matched_point["tarif_mid"]
            tlabel = matched_point["tarif_label"]
            zone_label = matched_point.get("Distance") or (zone["zones"] if zone else "Hors zone")
            source_tarif = f"Point référencé ({matched_point['LOCALITE']})"
        elif zone is not None:
            tmin = zone["tarif_min"]
            tmax = zone["tarif_max"]
            tmid = zone["tarif_mid"]
            tlabel = zone["tarif_label"]
            zone_label = zone["zones"]
            source_tarif = f"Zone tarifaire PostGIS ({zone_label})"
        else:
            d = sp["dist_evs_km"]
            if d <= 20:
                tmin, tmax, zone_label = 2000, 5000, "20 km (estimé)"
            elif d <= 50:
                tmin, tmax, zone_label = 5000, 5000, "50 km (estimé)"
            elif d <= 150:
                tmin, tmax, zone_label = 7500, 7500, "150 km (estimé)"
            elif d <= 200:
                tmin, tmax, zone_label = 9000, 9000, "200 km (estimé)"
            elif d <= 250:
                tmin, tmax, zone_label = 12000, 12000, "250 km (estimé)"
            elif d <= 350:
                tmin, tmax, zone_label = 13000, 13000, "350 km (estimé)"
            elif d <= 400:
                tmin, tmax, zone_label = 14000, 14000, "400 km (estimé)"
            elif d <= 550:
                tmin, tmax, zone_label = 17000, 17000, "550 km (estimé)"
            else:
                tmin, tmax, zone_label = 18000, 20000, "650 km+ (estimé)"
            tmid = round((tmin + tmax) / 2)
            tlabel = (
                f"{tmin:,} FCFA".replace(",", " ")
                if tmin == tmax
                else f"{tmin:,} à {tmax:,} FCFA".replace(",", " ")
            )
            source_tarif = "Estimation par distance au Site EVS"

        nr = sp.get("nearest_route")
        route_proj = [nr["closest_lon"], nr["closest_lat"]] if nr else None

        return {
            "lon": round(lon, 6),
            "lat": round(lat, 6),
            "utm_x": sp["utm_x"],
            "utm_y": sp["utm_y"],
            "site_evs": {"lon": self.site_evs_wgs84[0], "lat": self.site_evs_wgs84[1]},
            "tonnage": tonnage,
            "dist_evs_km": sp["dist_evs_km"],
            "est_road_km": round(sp["dist_evs_km"] * 1.22, 1),
            "zone_tarifaire": zone_label,
            "source_tarif": source_tarif,
            "tarif_unitaire_min": tmin,
            "tarif_unitaire_max": tmax,
            "tarif_unitaire_mid": tmid,
            "tarif_unitaire_label": tlabel,
            "cout_total_min": round(tmin * tonnage),
            "cout_total_max": round(tmax * tonnage),
            "cout_total_mid": round(tmid * tonnage),
            "region": matched_point["REGION"] if matched_point else (sp["region"] or "Hors limite"),
            "departement": matched_point["DEPARTEMEN"] if matched_point else (sp["departement"] or "Hors limite"),
            "concentration": sp["concentration"] or "Non classé",
            "nearest_route": nr,
            "nearest_route_km": nr["dist_km"] if nr else None,
            "nearest_route_point": route_proj,
            "nearest_delivery_points": nearest_pts,
            "matched_point": matched_point,
        }

    def add_point(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Ajoute un nouveau point de livraison dans PostgreSQL avec enrichissement PostGIS."""
        lon = float(payload["lon"])
        lat = float(payload["lat"])

        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                sp = self._spatial_enrich_wgs84(cur, lon, lat)
                region = (payload.get("REGION") or "").strip().upper() or (sp["region"] or "NON PRÉCISÉ").upper()
                dept = (payload.get("DEPARTEMEN") or "").strip().upper() or (sp["departement"] or "NON PRÉCISÉ").upper()
                zone = sp.get("zone")
                distance_zone = (payload.get("Distance") or "").strip() or (zone["zones"] if zone else "Non classé")
                tarif_t = (payload.get("Tarif_T") or "").strip() or (zone["tarif_base"] if zone else "0f")
                tmin, tmax, tmid, tlabel = parse_tarif(tarif_t)
                localite = str(payload.get("LOCALITE", "")).strip() or "Nouveau point"
                commune = str(payload.get("COMMUNE", "")).strip().upper() or dept
                milieu = str(payload.get("MILIEU", "RURAL")).strip().upper()

                cur.execute(
                    """
                    INSERT INTO points_livraison
                        (localite, commune, departemen, region, milieu, x_coord, y_coord,
                         distance, tarif_t, tarif_min, tarif_max, tarif_mid, tarif_label, geom)
                    VALUES
                        (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                         ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 32628))
                    RETURNING id;
                    """,
                    (
                        localite, commune, dept, region, milieu,
                        sp["utm_x"], sp["utm_y"], distance_zone, tarif_t,
                        tmin, tmax, tmid, tlabel, lon, lat,
                    ),
                )
                new_id = int(cur.fetchone()["id"])

        return self.get_point_by_id(new_id)

    def update_point(self, point_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Met à jour un point de livraison dans PostgreSQL."""
        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM points_livraison WHERE id = %s;", (point_id,))
                existing = cur.fetchone()
                if not existing:
                    raise KeyError(f"Point #{point_id} introuvable")

                localite = str(payload.get("LOCALITE") if payload.get("LOCALITE") is not None else existing["localite"]).strip()
                commune = str(payload.get("COMMUNE") if payload.get("COMMUNE") is not None else existing["commune"]).strip().upper()
                dept = str(payload.get("DEPARTEMEN") if payload.get("DEPARTEMEN") is not None else existing["departemen"]).strip().upper()
                region = str(payload.get("REGION") if payload.get("REGION") is not None else existing["region"]).strip().upper()
                milieu = str(payload.get("MILIEU") if payload.get("MILIEU") is not None else existing["milieu"]).strip().upper()
                distance = str(payload.get("Distance") if payload.get("Distance") is not None else existing["distance"]).strip()
                tarif_t = str(payload.get("Tarif_T") if payload.get("Tarif_T") is not None else existing["tarif_t"]).strip()
                tmin, tmax, tmid, tlabel = parse_tarif(tarif_t)

                if payload.get("lon") is not None and payload.get("lat") is not None:
                    lon, lat = float(payload["lon"]), float(payload["lat"])
                    sp = self._spatial_enrich_wgs84(cur, lon, lat)
                    cur.execute(
                        """
                        UPDATE points_livraison
                        SET localite=%s, commune=%s, departemen=%s, region=%s, milieu=%s,
                            distance=%s, tarif_t=%s, tarif_min=%s, tarif_max=%s, tarif_mid=%s, tarif_label=%s,
                            x_coord=%s, y_coord=%s,
                            geom=ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 32628)
                        WHERE id=%s;
                        """,
                        (
                            localite, commune, dept, region, milieu,
                            distance, tarif_t, tmin, tmax, tmid, tlabel,
                            sp["utm_x"], sp["utm_y"], lon, lat, point_id,
                        ),
                    )
                else:
                    cur.execute(
                        """
                        UPDATE points_livraison
                        SET localite=%s, commune=%s, departemen=%s, region=%s, milieu=%s,
                            distance=%s, tarif_t=%s, tarif_min=%s, tarif_max=%s, tarif_mid=%s, tarif_label=%s
                        WHERE id=%s;
                        """,
                        (
                            localite, commune, dept, region, milieu,
                            distance, tarif_t, tmin, tmax, tmid, tlabel, point_id,
                        ),
                    )
        return self.get_point_by_id(point_id)

    def delete_point(self, point_id: int) -> bool:
        """Supprime un point de livraison dans PostgreSQL."""
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM points_livraison WHERE id = %s;", (point_id,))
                return cur.rowcount > 0

    def export_points_csv(self) -> str:
        """Exporte les points de livraison au format CSV."""
        pts = [ft["properties"] for ft in self.get_points_wgs84()["features"]]
        buf = io.StringIO()
        buf.write("\ufeff")
        fieldnames = [
            "id", "LOCALITE", "COMMUNE", "DEPARTEMEN", "REGION", "MILIEU",
            "Distance", "Tarif_T", "tarif_mid", "dist_evs_km", "concentration",
            "lon", "lat", "X_COORD", "Y_COORD",
        ]
        writer = csv.DictWriter(buf, fieldnames=fieldnames, delimiter=";", extrasaction="ignore")
        writer.writeheader()
        for row in pts:
            writer.writerow(row)
        return buf.getvalue()

    # ---------------- GESTION DES VENTES / COMMANDES DE LIVRAISON ----------------
    _VENTE_SELECT_SQL = """
        SELECT id,
               COALESCE(numero_fiche, 'EVS-LIV-' || LPAD(id::text, 4, '0')) AS numero_fiche,
               TO_CHAR(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI') AS date_creation,
               client_nom,
               COALESCE(client_contact, '') AS client_contact,
               produit, tonnage, point_id, localite, region, departement,
               zone_tarifaire, dist_evs_km, tarif_unitaire_min, tarif_unitaire_max,
               cout_total_min, cout_total_max,
               prix_chauffeur,
               COALESCE(chauffeur_nom, '') AS chauffeur_nom,
               COALESCE(chauffeur_prenom, '') AS chauffeur_prenom,
               COALESCE(chauffeur_tel, '') AS chauffeur_tel,
               COALESCE(chauffeur_plaque, '') AS chauffeur_plaque,
               pesage_entree,
               pesage_sortie,
               COALESCE(date_chargement, '') AS date_chargement,
               COALESCE(heure_entree, '') AS heure_entree,
               COALESCE(heure_sortie, '') AS heure_sortie,
               statut,
               COALESCE(notes, '') AS notes,
               ROUND(ST_X(ST_Transform(geom, 4326))::numeric, 6)::double precision AS lon,
               ROUND(ST_Y(ST_Transform(geom, 4326))::numeric, 6)::double precision AS lat,
               ROUND(ST_X(geom)::numeric, 2)::double precision AS utm_x,
               ROUND(ST_Y(geom)::numeric, 2)::double precision AS utm_y
        FROM ventes_livraisons
    """

    def list_ventes(self) -> list[dict[str, Any]]:
        """Liste toutes les ventes et fiches de livraison enregistrées dans `ventes_livraisons`."""
        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute(self._VENTE_SELECT_SQL + " ORDER BY id DESC;")
                return [dict(r) for r in cur.fetchall()]

    def get_vente_by_id(self, vente_id: int) -> dict[str, Any]:
        """Retourne une fiche de livraison complète par son identifiant."""
        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute(self._VENTE_SELECT_SQL + " WHERE id = %s LIMIT 1;", (vente_id,))
                row = cur.fetchone()
                if not row:
                    raise KeyError(f"Livraison #{vente_id} introuvable")
                return dict(row)

    @staticmethod
    def _parse_optional_int(val: Any) -> int | None:
        if val is None or str(val).strip() == "":
            return None
        return max(0, int(round(float(str(val).replace(" ", "")))))

    @staticmethod
    def _parse_optional_float(val: Any) -> float | None:
        if val is None or str(val).strip() == "":
            return None
        cleaned = str(val).replace(" ", "").replace(",", ".")
        return max(0.0, round(float(cleaned), 2))

    def create_vente(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Enregistre une livraison/commande et génère sa fiche complète."""
        client_nom = str(payload.get("client_nom") or "").strip()
        if not client_nom:
            raise ValueError("Le nom du client ou de l'entreprise est requis.")
        client_contact = str(payload.get("client_contact") or "").strip()
        tonnage = max(0.1, float(payload.get("tonnage", 1.0)))
        point_id = payload.get("point_id")
        lon = payload.get("lon")
        lat = payload.get("lat")

        sim = self.simulate_delivery(
            lon=float(lon) if lon is not None else None,
            lat=float(lat) if lat is not None else None,
            point_id=int(point_id) if point_id else None,
            tonnage=tonnage,
        )
        localite = str(payload.get("localite") or "").strip() or (
            sim["matched_point"]["LOCALITE"] if sim["matched_point"] else f"{sim['departement']} ({sim['lat']}, {sim['lon']})"
        )
        produit = str(payload.get("produit") or "Transport marchandise").strip()
        statut = str(payload.get("statut") or "Confirmée").strip()
        notes = str(payload.get("notes") or "").strip()
        prix_chauffeur = self._parse_optional_int(payload.get("prix_chauffeur"))
        if prix_chauffeur is None:
            prix_chauffeur = round((sim["cout_total_min"] + sim["cout_total_max"]) / 2)
        chauffeur_nom = str(payload.get("chauffeur_nom") or "").strip().upper()
        chauffeur_prenom = str(payload.get("chauffeur_prenom") or "").strip()
        chauffeur_tel = str(payload.get("chauffeur_tel") or "").strip()
        chauffeur_plaque = str(payload.get("chauffeur_plaque") or "").strip().upper()
        pesage_entree = self._parse_optional_float(payload.get("pesage_entree"))
        pesage_sortie = self._parse_optional_float(payload.get("pesage_sortie"))
        date_chargement = str(payload.get("date_chargement") or "").strip()
        heure_entree = str(payload.get("heure_entree") or "").strip()
        heure_sortie = str(payload.get("heure_sortie") or "").strip()

        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO ventes_livraisons
                        (client_nom, client_contact, produit, tonnage, point_id, localite, region, departement,
                         zone_tarifaire, dist_evs_km, tarif_unitaire_min, tarif_unitaire_max,
                         cout_total_min, cout_total_max, prix_chauffeur,
                         chauffeur_nom, chauffeur_prenom, chauffeur_tel, chauffeur_plaque,
                         pesage_entree, pesage_sortie, date_chargement, heure_entree, heure_sortie,
                         statut, notes, geom)
                    VALUES
                        (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                         ST_Transform(ST_SetSRID(ST_MakePoint(%s, %s), 4326), 32628))
                    RETURNING id;
                    """,
                    (
                        client_nom,
                        client_contact,
                        produit,
                        tonnage,
                        int(point_id) if point_id else None,
                        localite,
                        sim["region"],
                        sim["departement"],
                        sim["zone_tarifaire"],
                        sim["dist_evs_km"],
                        sim["tarif_unitaire_min"],
                        sim["tarif_unitaire_max"],
                        sim["cout_total_min"],
                        sim["cout_total_max"],
                        prix_chauffeur,
                        chauffeur_nom,
                        chauffeur_prenom,
                        chauffeur_tel,
                        chauffeur_plaque,
                        pesage_entree,
                        pesage_sortie,
                        date_chargement,
                        heure_entree,
                        heure_sortie,
                        statut,
                        notes,
                        sim["lon"],
                        sim["lat"],
                    ),
                )
                new_id = int(cur.fetchone()["id"])
                cur.execute(
                    "UPDATE ventes_livraisons SET numero_fiche = %s WHERE id = %s;",
                    (f"EVS-LIV-{new_id:04d}", new_id),
                )

        return self.get_vente_by_id(new_id)

    def update_vente(self, vente_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Met à jour les informations complètes d'une fiche de livraison."""
        existing = self.get_vente_by_id(vente_id)
        client_nom = str(payload.get("client_nom") if payload.get("client_nom") is not None else existing["client_nom"]).strip()
        if not client_nom:
            raise ValueError("Le nom du client ou de l'entreprise est requis.")
        client_contact = str(payload.get("client_contact") if payload.get("client_contact") is not None else existing["client_contact"]).strip()
        produit = str(payload.get("produit") if payload.get("produit") is not None else existing["produit"]).strip()
        localite = str(payload.get("localite") if payload.get("localite") is not None else existing["localite"]).strip()
        statut = str(payload.get("statut") if payload.get("statut") is not None else existing["statut"]).strip()
        notes = str(payload.get("notes") if payload.get("notes") is not None else existing["notes"]).strip()
        chauffeur_nom = str(payload.get("chauffeur_nom") if payload.get("chauffeur_nom") is not None else existing["chauffeur_nom"]).strip().upper()
        chauffeur_prenom = str(payload.get("chauffeur_prenom") if payload.get("chauffeur_prenom") is not None else existing["chauffeur_prenom"]).strip()
        chauffeur_tel = str(payload.get("chauffeur_tel") if payload.get("chauffeur_tel") is not None else existing["chauffeur_tel"]).strip()
        chauffeur_plaque = str(payload.get("chauffeur_plaque") if payload.get("chauffeur_plaque") is not None else existing["chauffeur_plaque"]).strip().upper()
        prix_chauffeur = (
            self._parse_optional_int(payload.get("prix_chauffeur"))
            if "prix_chauffeur" in payload
            else existing["prix_chauffeur"]
        )
        pesage_entree = (
            self._parse_optional_float(payload.get("pesage_entree"))
            if "pesage_entree" in payload
            else existing.get("pesage_entree")
        )
        pesage_sortie = (
            self._parse_optional_float(payload.get("pesage_sortie"))
            if "pesage_sortie" in payload
            else existing.get("pesage_sortie")
        )
        date_chargement = str(payload.get("date_chargement") if payload.get("date_chargement") is not None else existing.get("date_chargement", "")).strip()
        heure_entree = str(payload.get("heure_entree") if payload.get("heure_entree") is not None else existing.get("heure_entree", "")).strip()
        heure_sortie = str(payload.get("heure_sortie") if payload.get("heure_sortie") is not None else existing.get("heure_sortie", "")).strip()

        tonnage = max(0.1, float(payload.get("tonnage") if payload.get("tonnage") is not None else existing["tonnage"]))
        cout_total_min = round(existing["tarif_unitaire_min"] * tonnage)
        cout_total_max = round(existing["tarif_unitaire_max"] * tonnage)

        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE ventes_livraisons
                    SET client_nom=%s, client_contact=%s, produit=%s, tonnage=%s,
                        cout_total_min=%s, cout_total_max=%s,
                        localite=%s, prix_chauffeur=%s,
                        chauffeur_nom=%s, chauffeur_prenom=%s, chauffeur_tel=%s, chauffeur_plaque=%s,
                        pesage_entree=%s, pesage_sortie=%s, date_chargement=%s, heure_entree=%s, heure_sortie=%s,
                        statut=%s, notes=%s
                    WHERE id=%s;
                    """,
                    (
                        client_nom, client_contact, produit, tonnage,
                        cout_total_min, cout_total_max,
                        localite, prix_chauffeur,
                        chauffeur_nom, chauffeur_prenom, chauffeur_tel, chauffeur_plaque,
                        pesage_entree, pesage_sortie, date_chargement, heure_entree, heure_sortie,
                        statut, notes, vente_id,
                    ),
                )
        return self.get_vente_by_id(vente_id)

    def update_vente_statut(self, vente_id: int, statut: str) -> dict[str, Any]:
        """Met à jour le statut d'une vente (Devis, Confirmée, Livrée, Annulée)."""
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE ventes_livraisons SET statut = %s WHERE id = %s;", (statut, vente_id))
                if cur.rowcount == 0:
                    raise KeyError(f"Vente #{vente_id} introuvable")
        return self.get_vente_by_id(vente_id)

    def delete_vente(self, vente_id: int) -> bool:
        """Supprime une vente."""
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM ventes_livraisons WHERE id = %s;", (vente_id,))
                return cur.rowcount > 0

    def export_ventes_csv(self) -> str:
        """Exporte le journal des ventes et fiches de livraison en CSV."""
        rows = self.list_ventes()
        buf = io.StringIO()
        buf.write("\ufeff")
        fieldnames = [
            "id", "numero_fiche", "date_creation", "client_nom", "client_contact", "produit", "tonnage",
            "localite", "departement", "region", "zone_tarifaire", "dist_evs_km",
            "tarif_unitaire_min", "tarif_unitaire_max", "cout_total_min", "cout_total_max",
            "prix_chauffeur", "chauffeur_nom", "chauffeur_prenom", "chauffeur_tel", "chauffeur_plaque",
            "pesage_entree", "pesage_sortie", "date_chargement", "heure_entree", "heure_sortie",
            "statut", "notes", "lon", "lat", "utm_x", "utm_y",
        ]
        writer = csv.DictWriter(buf, fieldnames=fieldnames, delimiter=";", extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow(r)
        return buf.getvalue()

    def get_analytics(self) -> dict[str, Any]:
        """Calcule les KPIs et agrégations directement via SQL / PostGIS."""
        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT
                        COUNT(*) AS total_points,
                        COUNT(DISTINCT region) AS regions_covered,
                        COUNT(DISTINCT departemen) AS depts_covered,
                        COUNT(*) FILTER (WHERE milieu = 'URBAIN') AS urbain_count,
                        COUNT(*) FILTER (WHERE milieu = 'RURAL') AS rural_count,
                        COALESCE(ROUND(AVG(tarif_mid) FILTER (WHERE tarif_mid > 0)), 0)::int AS avg_tarif,
                        COALESCE(MIN(tarif_mid) FILTER (WHERE tarif_mid > 0), 0)::int AS min_tarif,
                        COALESCE(MAX(tarif_mid) FILTER (WHERE tarif_mid > 0), 0)::int AS max_tarif,
                        COALESCE(ROUND(AVG(ST_Distance(p.geom, s.geom) / 1000.0)::numeric, 1), 0)::double precision AS avg_dist_km,
                        COALESCE(ROUND(MAX(ST_Distance(p.geom, s.geom) / 1000.0)::numeric, 1), 0)::double precision AS max_dist_km
                    FROM points_livraison p
                    CROSS JOIN (SELECT geom FROM site_evs LIMIT 1) s;
                    """
                )
                kpi_pts = dict(cur.fetchone())

                cur.execute(
                    """
                    SELECT
                        (SELECT COUNT(*) FROM limites_regionales) AS total_regions,
                        (SELECT COUNT(*) FROM limites_departementales) AS total_depts,
                        (SELECT COUNT(*) FROM zones_tarifaires) AS zones_count,
                        (SELECT COALESCE(ROUND(SUM(length_km)::numeric, 1), 0)::double precision FROM routes) AS total_road_km,
                        (SELECT COALESCE(ROUND(SUM(length_km) FILTER (WHERE revet = 'Bitumé')::numeric, 1), 0)::double precision FROM routes) AS paved_km,
                        (SELECT COUNT(*) FROM ventes_livraisons) AS ventes_count,
                        (SELECT COALESCE(ROUND(SUM(tonnage)::numeric, 1), 0)::double precision FROM ventes_livraisons WHERE statut != 'Annulée') AS ventes_tonnage,
                        (SELECT COALESCE(SUM((cout_total_min + cout_total_max) / 2), 0)::bigint FROM ventes_livraisons WHERE statut != 'Annulée') AS ventes_ca_estime;
                    """
                )
                kpi_ref = dict(cur.fetchone())

                cur.execute(
                    """
                    SELECT region,
                           COUNT(*) AS count,
                           COALESCE(ROUND(AVG(tarif_mid) FILTER (WHERE tarif_mid > 0)), 0)::int AS avg_tarif,
                           ROUND(AVG(ST_Distance(p.geom, s.geom) / 1000.0)::numeric, 1)::double precision AS avg_dist_km
                    FROM points_livraison p
                    CROSS JOIN (SELECT geom FROM site_evs LIMIT 1) s
                    GROUP BY region
                    ORDER BY count DESC, region;
                    """
                )
                regions_stats = [dict(r) for r in cur.fetchall()]

                cur.execute(
                    """
                    SELECT COALESCE(distance, 'Autre') AS zone,
                           COUNT(*) AS count,
                           COALESCE(ROUND(AVG(tarif_mid) FILTER (WHERE tarif_mid > 0)), 0)::int AS avg_tarif
                    FROM points_livraison
                    GROUP BY distance
                    ORDER BY CASE distance
                        WHEN '0 à 20 km' THEN 1
                        WHEN '20 à 50 km' THEN 2
                        WHEN '50 à 150 km' THEN 3
                        WHEN '150 à 200 km' THEN 4
                        WHEN '200 à 250 km' THEN 5
                        WHEN '350 à 400 km' THEN 6
                        WHEN 'Zone Casa 1' THEN 7
                        WHEN 'Zone Casa 2' THEN 8
                        ELSE 99 END;
                    """
                )
                zones_stats = [dict(r) for r in cur.fetchall()]

                cur.execute(
                    """
                    SELECT COALESCE(c.degre, 'Non classé') AS degre,
                           COUNT(*) AS count
                    FROM points_livraison p
                    LEFT JOIN LATERAL (
                        SELECT degre, dn
                        FROM concentration_spatiale c
                        WHERE ST_Contains(c.geom, p.geom)
                        LIMIT 1
                    ) c ON TRUE
                    GROUP BY c.degre, c.dn
                    ORDER BY COALESCE(c.dn, -1) DESC;
                    """
                )
                conc_stats = [dict(r) for r in cur.fetchall()]

                cur.execute(
                    """
                    SELECT class_dtgc AS classe,
                           ROUND(COALESCE(SUM(length_km) FILTER (WHERE revet = 'Bitumé'), 0)::numeric, 1)::double precision AS bitume,
                           ROUND(COALESCE(SUM(length_km) FILTER (WHERE revet != 'Bitumé'), 0)::numeric, 1)::double precision AS non_bitume,
                           ROUND(SUM(length_km)::numeric, 1)::double precision AS total
                    FROM routes
                    GROUP BY class_dtgc
                    ORDER BY total DESC;
                    """
                )
                road_stats = [dict(r) for r in cur.fetchall()]

        total_road_km = kpi_ref["total_road_km"]
        paved_pct = round((kpi_ref["paved_km"] / total_road_km) * 100, 1) if total_road_km else 0.0

        return {
            "kpis": {
                **kpi_pts,
                "total_regions": kpi_ref["total_regions"],
                "total_depts": kpi_ref["total_depts"],
                "total_road_km": total_road_km,
                "paved_pct": paved_pct,
                "zones_count": kpi_ref["zones_count"],
                "ventes_count": kpi_ref["ventes_count"],
                "ventes_tonnage": kpi_ref["ventes_tonnage"],
                "ventes_ca_estime": kpi_ref["ventes_ca_estime"],
            },
            "regions": regions_stats,
            "zones": zones_stats,
            "concentration": conc_stats,
            "routes": road_stats,
            "milieu": [
                {"label": "Rural", "count": kpi_pts["rural_count"]},
                {"label": "Urbain", "count": kpi_pts["urbain_count"]},
            ],
        }

    # ---------------- AUTHENTIFICATION & UTILISATEURS ----------------
    TRANSPORT_ALLOWED_ROLES = ("super_admin", "transport_manager", "finance", "directeur", "transport_viewer")

    def authenticate_user(self, email: str, password: str) -> dict[str, Any] | None:
        """Vérifie les identifiants et s'assure que le rôle appartient au domaine Transport (ou super_admin)."""
        email_clean = (email or "").strip().lower()
        if not email_clean or not password:
            return None
        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, email, full_name, role, password_hash, is_active
                    FROM utilisateurs
                    WHERE LOWER(email) = %s
                    LIMIT 1;
                    """,
                    (email_clean,),
                )
                row = cur.fetchone()
                if not row or not row["is_active"]:
                    return None
                if row["role"] not in self.TRANSPORT_ALLOWED_ROLES:
                    return None
                if not check_password_hash(row["password_hash"], password):
                    return None
                cur.execute("UPDATE utilisateurs SET last_login = NOW() WHERE id = %s;", (row["id"],))
                return {
                    "id": row["id"],
                    "email": row["email"],
                    "full_name": row["full_name"],
                    "role": row["role"],
                }

    def get_super_admin_by_email(self, email: str) -> dict[str, Any] | None:
        """Retourne le profil super_admin actif pour le SSO inter-plateformes."""
        email_clean = (email or "").strip().lower()
        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, email, full_name, role, is_active
                    FROM utilisateurs
                    WHERE LOWER(email) = %s AND role = 'super_admin' AND is_active = TRUE
                    LIMIT 1;
                    """,
                    (email_clean,),
                )
                row = cur.fetchone()
                if not row:
                    return None
                cur.execute("UPDATE utilisateurs SET last_login = NOW() WHERE id = %s;", (row["id"],))
                return {
                    "id": row["id"],
                    "email": row["email"],
                    "full_name": row["full_name"],
                    "role": row["role"],
                }

    def list_users(self) -> list[dict[str, Any]]:
        """Liste les comptes utilisateurs (avec mot de passe mémorisé pour l'administrateur)."""
        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, email, full_name, role, is_active,
                           COALESCE(password_plain, '') AS password_plain,
                           TO_CHAR(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI') AS created_at,
                           TO_CHAR(last_login AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI') AS last_login
                    FROM utilisateurs
                    ORDER BY id;
                    """
                )
                return [dict(r) for r in cur.fetchall()]

    def create_user(self, email: str, full_name: str, role: str, password: str) -> dict[str, Any]:
        """Crée un nouvel utilisateur EVS."""
        email_clean = (email or "").strip().lower()
        full_name = (full_name or "").strip()
        if not email_clean or "@" not in email_clean:
            raise ValueError("Adresse email invalide.")
        if not full_name:
            raise ValueError("Le nom complet est requis.")
        if len(password or "") < 6:
            raise ValueError("Le mot de passe doit contenir au moins 6 caractères.")
        role_clean = role if role in self.TRANSPORT_ALLOWED_ROLES else "transport_manager"

        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM utilisateurs WHERE LOWER(email) = %s;", (email_clean,))
                if cur.fetchone():
                    raise ValueError("Un compte avec cet email existe déjà.")
                cur.execute(
                    """
                    INSERT INTO utilisateurs (email, full_name, role, password_hash, password_plain, is_active)
                    VALUES (%s, %s, %s, %s, %s, TRUE)
                    RETURNING id, email, full_name, role, is_active,
                              COALESCE(password_plain, '') AS password_plain,
                              TO_CHAR(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI') AS created_at,
                              NULL::text AS last_login;
                    """,
                    (email_clean, full_name, role_clean, generate_password_hash(password), password),
                )
                return dict(cur.fetchone())

    ALL_VALID_ROLES = (
        "super_admin",
        "transport_manager",
        "finance",
        "directeur",
        "transport_viewer",
        "rse_manager",
        "viewer",
    )

    def update_user(self, user_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        """Met à jour un compte utilisateur (email, nom, rôle, statut, mot de passe)."""
        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM utilisateurs WHERE id = %s;", (user_id,))
                existing = cur.fetchone()
                if not existing:
                    raise KeyError(f"Utilisateur #{user_id} introuvable")

                if "email" in payload:
                    email_clean = str(payload.get("email") or "").strip().lower()
                    if not email_clean or "@" not in email_clean:
                        raise ValueError("Adresse email invalide.")
                    cur.execute(
                        "SELECT id FROM utilisateurs WHERE LOWER(email) = %s AND id != %s;",
                        (email_clean, user_id),
                    )
                    if cur.fetchone():
                        raise ValueError("Un autre compte utilise déjà cet email.")
                else:
                    email_clean = existing["email"]

                if "full_name" in payload:
                    full_name = str(payload.get("full_name") or "").strip()
                    if not full_name:
                        raise ValueError("Le nom complet est requis.")
                else:
                    full_name = existing["full_name"]

                if "role" in payload:
                    role = str(payload.get("role") or "").strip()
                    if role not in self.ALL_VALID_ROLES:
                        raise ValueError("Rôle utilisateur invalide.")
                else:
                    role = existing["role"]

                is_active = bool(payload["is_active"]) if "is_active" in payload else existing["is_active"]
                new_pwd = payload.get("password")
                if new_pwd is not None and str(new_pwd) != "":
                    if len(str(new_pwd)) < 6:
                        raise ValueError("Le mot de passe doit contenir au moins 6 caractères.")
                    cur.execute(
                        """
                        UPDATE utilisateurs
                        SET email=%s, full_name=%s, role=%s, is_active=%s, password_hash=%s, password_plain=%s
                        WHERE id=%s;
                        """,
                        (email_clean, full_name, role, is_active, generate_password_hash(str(new_pwd)), str(new_pwd), user_id),
                    )
                else:
                    cur.execute(
                        "UPDATE utilisateurs SET email=%s, full_name=%s, role=%s, is_active=%s WHERE id=%s;",
                        (email_clean, full_name, role, is_active, user_id),
                    )
                cur.execute(
                    """
                    SELECT id, email, full_name, role, is_active,
                           COALESCE(password_plain, '') AS password_plain,
                           TO_CHAR(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI') AS created_at,
                           TO_CHAR(last_login AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI') AS last_login
                    FROM utilisateurs WHERE id = %s;
                    """,
                    (user_id,),
                )
                return dict(cur.fetchone())

    def delete_user(self, user_id: int) -> bool:
        """Supprime un utilisateur."""
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM utilisateurs WHERE id = %s;", (user_id,))
                return cur.rowcount > 0

    def get_user_by_id(self, user_id: int) -> dict[str, Any]:
        """Retourne un utilisateur (sans mot de passe) par son identifiant."""
        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, email, full_name, role, is_active,
                           TO_CHAR(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI') AS created_at,
                           TO_CHAR(last_login AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI') AS last_login
                    FROM utilisateurs WHERE id = %s LIMIT 1;
                    """,
                    (user_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise KeyError(f"Utilisateur #{user_id} introuvable")
                return dict(row)

    # ---------------- JOURNAL D'AUDIT SUPER ADMIN ----------------
    def log_audit(
        self,
        actor: dict[str, Any] | None,
        action: str,
        entity_type: str,
        entity_id: Any = None,
        entity_label: str | None = None,
        details: dict[str, Any] | None = None,
        ip_address: str | None = None,
    ) -> None:
        """Enregistre une action tracée dans `audit_logs`."""
        actor = actor or {}
        actor_id = actor.get("id")
        actor_name = str(actor.get("full_name") or "Système").strip()
        actor_email = str(actor.get("email") or "system@elephantvert.sn").strip()
        actor_role = str(actor.get("role") or "system").strip()
        eid = str(entity_id) if entity_id is not None else None
        elabel = str(entity_label or "").strip() or None
        payload_json = json.dumps(details or {}, ensure_ascii=False, default=str)

        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO audit_logs
                        (actor_id, actor_name, actor_email, actor_role,
                         action, entity_type, entity_id, entity_label, details, ip_address)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s);
                    """,
                    (
                        actor_id,
                        actor_name,
                        actor_email,
                        actor_role,
                        action.upper(),
                        entity_type,
                        eid,
                        elabel,
                        payload_json,
                        ip_address,
                    ),
                )

    def list_audit_logs(
        self,
        limit: int = 250,
        action: str | None = None,
        entity_type: str | None = None,
        search: str | None = None,
    ) -> dict[str, Any]:
        """Retourne les entrées du journal d'audit et un résumé global pour le Super Admin."""
        limit = max(1, min(int(limit or 250), 1000))
        clauses: list[str] = []
        params: list[Any] = []

        if action:
            clauses.append("action = %s")
            params.append(action.strip().upper())
        if entity_type:
            clauses.append("entity_type = %s")
            params.append(entity_type.strip())
        if search and search.strip():
            q = f"%{search.strip()}%"
            clauses.append(
                """(
                    actor_name ILIKE %s
                    OR actor_email ILIKE %s
                    OR COALESCE(entity_label, '') ILIKE %s
                    OR COALESCE(entity_id, '') ILIKE %s
                    OR details::text ILIKE %s
                )"""
            )
            params.extend([q, q, q, q, q])

        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""

        with get_conn(dict_cursor=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT id,
                           TO_CHAR(created_at AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS') AS date_heure,
                           actor_id, actor_name, actor_email, actor_role,
                           action, entity_type, entity_id, entity_label,
                           details, COALESCE(ip_address, '') AS ip_address
                    FROM audit_logs
                    {where_sql}
                    ORDER BY created_at DESC, id DESC
                    LIMIT %s;
                    """,
                    (*params, limit),
                )
                logs = [dict(r) for r in cur.fetchall()]

                cur.execute(
                    """
                    SELECT
                        COUNT(*)::int AS total,
                        COUNT(*) FILTER (WHERE action = 'CREATE')::int AS creates,
                        COUNT(*) FILTER (WHERE action = 'UPDATE')::int AS updates,
                        COUNT(*) FILTER (WHERE action = 'DELETE')::int AS deletes,
                        COUNT(*) FILTER (WHERE action = 'LOGIN')::int AS logins,
                        COUNT(*) FILTER (WHERE action = 'RESET')::int AS resets
                    FROM audit_logs;
                    """
                )
                summary = dict(cur.fetchone() or {})
        return {"logs": logs, "summary": summary}

    def export_audit_csv(
        self,
        action: str | None = None,
        entity_type: str | None = None,
        search: str | None = None,
    ) -> str:
        """Exporte le journal d'audit au format CSV."""
        data = self.list_audit_logs(limit=1000, action=action, entity_type=entity_type, search=search)
        buf = io.StringIO()
        buf.write("\ufeff")
        fieldnames = [
            "id", "date_heure", "actor_name", "actor_email", "actor_role",
            "action", "entity_type", "entity_id", "entity_label", "ip_address", "details",
        ]
        writer = csv.DictWriter(buf, fieldnames=fieldnames, delimiter=";", extrasaction="ignore")
        writer.writeheader()
        for row in data["logs"]:
            item = dict(row)
            item["details"] = json.dumps(item.get("details") or {}, ensure_ascii=False)
            writer.writerow(item)
        return buf.getvalue()
