"""
Application Web Flask pour la plateforme WebSIG EVS (Sénégal) connectée à PostgreSQL / PostGIS (`vente`).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from flask import Flask, Response, jsonify, render_template, request

from geo_engine import GeoPlatformEngine

RUNTIME_DIR = Path(__file__).resolve().parent
SOURCE_DIR = Path(os.environ.get("EVS_DATA_DIR", str(RUNTIME_DIR.parent)))

app = Flask(__name__, template_folder="templates", static_folder="static")
engine = GeoPlatformEngine(source_dir=SOURCE_DIR, runtime_dir=RUNTIME_DIR)


@app.route("/")
def index() -> str:
    """Page principale de la plateforme WebSIG."""
    return render_template("index.html")


@app.route("/api/meta", methods=["GET"])
def api_meta():
    """Métadonnées globales depuis PostgreSQL/PostGIS."""
    return jsonify(engine.get_meta())


@app.route("/api/layers/<layer_name>", methods=["GET"])
def api_layer(layer_name: str):
    """Retourne une couche géographique au format GeoJSON WGS84."""
    try:
        data = engine.get_wgs84_layer(layer_name)
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    resp = jsonify(data)
    if layer_name == "points":
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.route("/api/analytics", methods=["GET"])
def api_analytics():
    """Retourne les KPIs et agrégations statistiques depuis PostgreSQL/PostGIS."""
    return jsonify(engine.get_analytics())


@app.route("/api/simulate", methods=["POST"])
def api_simulate():
    """Calcule une simulation tarifaire et spatiale via PostGIS."""
    payload = request.get_json(silent=True) or {}
    try:
        result = engine.simulate_delivery(
            lon=payload.get("lon"),
            lat=payload.get("lat"),
            point_id=payload.get("point_id"),
            tonnage=payload.get("tonnage", 1.0),
        )
        return jsonify(result)
    except (ValueError, TypeError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/points", methods=["GET"])
def api_list_points():
    """Liste tous les points de livraison enrichis."""
    fc = engine.get_points_wgs84()
    return jsonify([ft["properties"] for ft in fc["features"]])


@app.route("/api/points", methods=["POST"])
def api_create_point():
    """Crée un nouveau point de livraison dans PostgreSQL avec enrichissement PostGIS."""
    payload = request.get_json(silent=True) or {}
    if payload.get("lon") is None or payload.get("lat") is None:
        return jsonify({"error": "Les coordonnées lon et lat sont requises."}), 400
    try:
        created = engine.add_point(payload)
        return jsonify(created), 201
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/points/<int:point_id>", methods=["PUT"])
def api_update_point(point_id: int):
    """Met à jour un point de livraison existant dans PostgreSQL."""
    payload = request.get_json(silent=True) or {}
    try:
        updated = engine.update_point(point_id, payload)
        return jsonify(updated)
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/points/<int:point_id>", methods=["DELETE"])
def api_delete_point(point_id: int):
    """Supprime un point de livraison."""
    if not engine.delete_point(point_id):
        return jsonify({"error": f"Point #{point_id} introuvable"}), 404
    return jsonify({"deleted": point_id})


@app.route("/api/points/reset", methods=["POST"])
def api_reset_points():
    """Restaure les 98 points de livraison d'origine dans PostgreSQL."""
    count = engine.reset_points_store()
    return jsonify({"reset": True, "count": count})


@app.route("/api/points/export/geojson", methods=["GET"])
def api_export_geojson():
    """Télécharge la couche des points de livraison en GeoJSON (WGS84)."""
    data = engine.get_points_wgs84()
    return Response(
        json.dumps(data, ensure_ascii=False, indent=2),
        mimetype="application/geo+json",
        headers={"Content-Disposition": "attachment; filename=points_de_livraison_wgs84.geojson"},
    )


@app.route("/api/points/export/csv", methods=["GET"])
def api_export_csv():
    """Télécharge la liste des points de livraison en CSV."""
    return Response(
        engine.export_points_csv(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=points_de_livraison.csv"},
    )


# ---------------- VENTES & COMMANDES DE LIVRAISON ----------------
@app.route("/api/ventes", methods=["GET"])
def api_list_ventes():
    """Liste les ventes / commandes enregistrées dans PostgreSQL (`ventes_livraisons`)."""
    return jsonify(engine.list_ventes())


@app.route("/api/ventes", methods=["POST"])
def api_create_vente():
    """Enregistre une nouvelle vente / commande de livraison."""
    payload = request.get_json(silent=True) or {}
    try:
        created = engine.create_vente(payload)
        return jsonify(created), 201
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/ventes/<int:vente_id>", methods=["PATCH"])
def api_update_vente(vente_id: int):
    """Met à jour le statut d'une vente."""
    payload = request.get_json(silent=True) or {}
    statut = str(payload.get("statut") or "").strip()
    if not statut:
        return jsonify({"error": "Statut requis."}), 400
    try:
        return jsonify(engine.update_vente_statut(vente_id, statut))
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404


@app.route("/api/ventes/<int:vente_id>", methods=["DELETE"])
def api_delete_vente(vente_id: int):
    """Supprime une vente."""
    if not engine.delete_vente(vente_id):
        return jsonify({"error": f"Vente #{vente_id} introuvable"}), 404
    return jsonify({"deleted": vente_id})


@app.route("/api/ventes/export/csv", methods=["GET"])
def api_export_ventes_csv():
    """Exporte les ventes en CSV."""
    return Response(
        engine.export_ventes_csv(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=ventes_livraisons.csv"},
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5050"))
    app.run(host="127.0.0.1", port=port, debug=False)
