"""
Application Web Flask pour la plateforme WebSIG Éléphant Vert Sénégal (EVS).
Gère l'authentification utilisateur, les APIs géospatiales, le simulateur
tarifaire, les ventes et la gestion des points de livraison.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import time
from datetime import timedelta
from functools import wraps
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from flask import Flask, Response, jsonify, redirect, render_template, request, session, url_for

from geo_engine import GeoPlatformEngine

RUNTIME_DIR = Path(__file__).resolve().parent
SOURCE_DIR = Path(os.environ.get("EVS_DATA_DIR", str(RUNTIME_DIR.parent)))
SSO_SECRET = os.environ.get("EVS_SSO_SECRET", "evs-senegal-cross-portal-sso-2026")
RSE_PORTAL_URL = os.environ.get("RSE_PORTAL_URL", "https://evs-geoportail-rse.up.railway.app")

app = Flask(__name__, template_folder="templates", static_folder="static")
app.secret_key = os.environ.get("SECRET_KEY", "evs-senegal-transport-session-2026")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(minutes=30)

engine = GeoPlatformEngine(source_dir=SOURCE_DIR, runtime_dir=RUNTIME_DIR)


def _current_user() -> dict[str, Any] | None:
    return session.get("user")


def _client_ip() -> str:
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.remote_addr or ""


def _diff_records(before: dict[str, Any], after: dict[str, Any], fields: list[str]) -> dict[str, dict[str, Any]]:
    changes: dict[str, dict[str, Any]] = {}
    for f in fields:
        b = before.get(f)
        a = after.get(f)
        if b != a:
            changes[f] = {"avant": b, "apres": a}
    return changes


def _log_action(
    action: str,
    entity_type: str,
    entity_id: Any = None,
    entity_label: str | None = None,
    details: dict[str, Any] | None = None,
    actor: dict[str, Any] | None = None,
) -> None:
    try:
        engine.log_audit(
            actor=actor or _current_user(),
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            entity_label=entity_label,
            details=details,
            ip_address=_client_ip(),
        )
    except Exception:
        pass


def _create_sso_token(email: str) -> str:
    payload = {"email": email.strip().lower(), "role": "super_admin", "exp": int(time.time()) + 120}
    raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    payload_b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    sig = hmac.new(SSO_SECRET.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{payload_b64}.{sig}"


def _verify_sso_token(token: str) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None
    try:
        payload_b64, sig = token.split(".", 1)
        expected_sig = hmac.new(SSO_SECRET.encode("utf-8"), payload_b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected_sig):
            return None
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        if data.get("role") != "super_admin":
            return None
        return data
    except Exception:
        return None


def login_required(fn: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if not _current_user():
            return redirect(url_for("login_page"))
        return fn(*args, **kwargs)

    return wrapper


def api_login_required(fn: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        if not _current_user():
            return jsonify({"error": "Authentification requise."}), 401
        return fn(*args, **kwargs)

    return wrapper


def api_write_required(fn: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        u = _current_user()
        if not u:
            return jsonify({"error": "Authentification requise."}), 401
        if u.get("role") not in ("super_admin", "transport_manager"):
            return jsonify({"error": "Accès en lecture seule : modification non autorisée."}), 403
        return fn(*args, **kwargs)

    return wrapper


def api_admin_required(fn: Callable[..., Any]) -> Callable[..., Any]:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        u = _current_user()
        if not u:
            return jsonify({"error": "Authentification requise."}), 401
        if u.get("role") != "super_admin":
            return jsonify({"error": "Droits Super Administrateur requis."}), 403
        return fn(*args, **kwargs)

    return wrapper


# ---------------- AUTHENTIFICATION ----------------
@app.route("/login", methods=["GET", "POST"])
def login_page():
    """Page de connexion avec identifiants utilisateurs EVS."""
    if request.method == "GET" and (request.args.get("switch") == "1" or request.args.get("timeout") == "1"):
        session.pop("user", None)
    if _current_user() and request.method == "GET":
        return redirect(url_for("index"))

    error = None
    info = None
    if request.method == "GET" and request.args.get("timeout") == "1":
        info = "Votre session a été déconnectée automatiquement après 30 minutes d'inactivité."
    if request.method == "POST":
        email = request.form.get("email", "")
        password = request.form.get("password", "")
        user = engine.authenticate_user(email, password)
        if user:
            session.permanent = True
            session["user"] = user
            _log_action("LOGIN", "session", user["id"], user["email"], {"methode": "formulaire"}, actor=user)
            return redirect(url_for("index"))
        error = "Identifiants incorrects ou compte désactivé."

    return render_template("login.html", error=error, info=info)


@app.route("/logout", methods=["GET", "POST"])
def logout_page():
    """Déconnecte l'utilisateur courant."""
    session.pop("user", None)
    return redirect(url_for("login_page"))


@app.route("/api/auth/login", methods=["POST"])
def api_auth_login():
    """Connexion JSON API."""
    payload = request.get_json(silent=True) or {}
    user = engine.authenticate_user(payload.get("email", ""), payload.get("password", ""))
    if not user:
        return jsonify({"error": "Identifiants incorrects ou compte désactivé."}), 401
    session.permanent = True
    session["user"] = user
    _log_action("LOGIN", "session", user["id"], user["email"], {"methode": "api"}, actor=user)
    return jsonify({"user": user})


@app.route("/api/auth/logout", methods=["POST"])
def api_auth_logout():
    session.pop("user", None)
    return jsonify({"ok": True})


@app.route("/api/auth/me", methods=["GET"])
def api_auth_me():
    u = _current_user()
    if not u:
        return jsonify({"authenticated": False}), 401
    return jsonify({"authenticated": True, "user": u})


@app.route("/switch/to-rse", methods=["GET"])
@app.route("/sso/to-rse", methods=["GET"])
@login_required
def sso_to_rse():
    """Bascule vers EVS RSE GeoPortail (SSO pour SuperAdmin, demande de connexion pour les autres)."""
    u = _current_user()
    if u and u.get("role") == "super_admin":
        token = _create_sso_token(u["email"])
        return redirect(f"{RSE_PORTAL_URL.rstrip('/')}/?sso={quote(token)}")
    return redirect(f"{RSE_PORTAL_URL.rstrip('/')}/login?switch=1")


@app.route("/sso/login", methods=["GET"])
def sso_login():
    """Connexion SuperAdmin depuis EVS RSE GeoPortail via jeton SSO signé."""
    token = request.args.get("token", "")
    data = _verify_sso_token(token)
    if not data:
        return render_template("login.html", error="Lien de bascule expiré ou invalide. Connectez-vous avec vos identifiants."), 401
    user = engine.get_super_admin_by_email(data.get("email", ""))
    if not user:
        return render_template("login.html", error="Compte Super Administrateur introuvable ou désactivé."), 403
    session.permanent = True
    session["user"] = user
    _log_action("LOGIN", "session", user["id"], user["email"], {"methode": "sso_rse"}, actor=user)
    return redirect(url_for("index"))


# ---------------- APPLICATION PRINCIPALE ----------------
@app.route("/")
@login_required
def index() -> str:
    """Page principale de la plateforme WebSIG."""
    return render_template("index.html", user=_current_user())


@app.route("/api/meta", methods=["GET"])
def api_meta():
    """Métadonnées globales (utilisé aussi par le healthcheck Railway)."""
    return jsonify(engine.get_meta())


@app.route("/api/layers/<layer_name>", methods=["GET"])
@api_login_required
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
@api_login_required
def api_analytics():
    """Retourne les KPIs et agrégations statistiques."""
    return jsonify(engine.get_analytics())


@app.route("/api/simulate", methods=["POST"])
@api_login_required
def api_simulate():
    """Calcule une simulation tarifaire et spatiale."""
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
@api_login_required
def api_list_points():
    """Liste tous les points de livraison enrichis."""
    fc = engine.get_points_wgs84()
    return jsonify([ft["properties"] for ft in fc["features"]])


@app.route("/api/points", methods=["POST"])
@api_write_required
def api_create_point():
    """Crée un nouveau point de livraison avec enrichissement spatial."""
    payload = request.get_json(silent=True) or {}
    if payload.get("lon") is None or payload.get("lat") is None:
        return jsonify({"error": "Les coordonnées lon et lat sont requises."}), 400
    try:
        created = engine.add_point(payload)
        _log_action(
            "CREATE",
            "localite",
            created["id"],
            created["LOCALITE"],
            {
                "localite": created.get("LOCALITE"),
                "commune": created.get("COMMUNE"),
                "departement": created.get("DEPARTEMEN"),
                "region": created.get("REGION"),
                "milieu": created.get("MILIEU"),
                "zone": created.get("Distance"),
                "tarif": created.get("tarif_label"),
                "dist_evs_km": created.get("dist_evs_km"),
                "lat": created.get("lat"),
                "lon": created.get("lon"),
            },
        )
        return jsonify(created), 201
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/points/<int:point_id>", methods=["PUT"])
@api_admin_required
def api_update_point(point_id: int):
    """Met à jour un point de livraison existant (réservé au Super Administrateur)."""
    payload = request.get_json(silent=True) or {}
    try:
        before = engine.get_point_by_id(point_id)
        updated = engine.update_point(point_id, payload)
        changes = _diff_records(
            before,
            updated,
            ["LOCALITE", "COMMUNE", "DEPARTEMEN", "REGION", "MILIEU", "Distance", "Tarif_T", "tarif_label", "lat", "lon"],
        )
        _log_action(
            "UPDATE",
            "localite",
            point_id,
            updated.get("LOCALITE"),
            {"changes": changes},
        )
        return jsonify(updated)
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/points/<int:point_id>", methods=["DELETE"])
@api_admin_required
def api_delete_point(point_id: int):
    """Supprime un point de livraison (réservé au Super Administrateur)."""
    try:
        before = engine.get_point_by_id(point_id)
    except KeyError:
        return jsonify({"error": f"Point #{point_id} introuvable"}), 404
    if not engine.delete_point(point_id):
        return jsonify({"error": f"Point #{point_id} introuvable"}), 404
    _log_action(
        "DELETE",
        "localite",
        point_id,
        before.get("LOCALITE"),
        {
            "supprime": {
                "localite": before.get("LOCALITE"),
                "commune": before.get("COMMUNE"),
                "departement": before.get("DEPARTEMEN"),
                "region": before.get("REGION"),
                "zone": before.get("Distance"),
                "tarif": before.get("tarif_label"),
                "lat": before.get("lat"),
                "lon": before.get("lon"),
            }
        },
    )
    return jsonify({"deleted": point_id})


@app.route("/api/points/reset", methods=["POST"])
@api_admin_required
def api_reset_points():
    """Restaure les 98 points de livraison d'origine (réservé au Super Administrateur)."""
    count = engine.reset_points_store()
    _log_action("RESET", "localite", "all", "Réinitialisation (98 points)", {"points_restaures": count})
    return jsonify({"reset": True, "count": count})


@app.route("/api/points/export/geojson", methods=["GET"])
@api_login_required
def api_export_geojson():
    """Télécharge la couche des points de livraison en GeoJSON (WGS84)."""
    data = engine.get_points_wgs84()
    return Response(
        json.dumps(data, ensure_ascii=False, indent=2),
        mimetype="application/geo+json",
        headers={"Content-Disposition": "attachment; filename=points_de_livraison_wgs84.geojson"},
    )


@app.route("/api/points/export/csv", methods=["GET"])
@api_login_required
def api_export_csv():
    """Télécharge la liste des points de livraison en CSV."""
    return Response(
        engine.export_points_csv(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=points_de_livraison.csv"},
    )


# ---------------- VENTES & COMMANDES DE LIVRAISON ----------------
@app.route("/api/ventes", methods=["GET"])
@api_login_required
def api_list_ventes():
    """Liste les ventes / commandes enregistrées."""
    return jsonify(engine.list_ventes())


@app.route("/api/ventes", methods=["POST"])
@api_write_required
def api_create_vente():
    """Enregistre une nouvelle vente / commande de livraison."""
    payload = request.get_json(silent=True) or {}
    try:
        created = engine.create_vente(payload)
        _log_action(
            "CREATE",
            "vente",
            created["numero_fiche"],
            f"{created['numero_fiche']} — {created['localite']}",
            {
                "numero_fiche": created.get("numero_fiche"),
                "client": created.get("client_nom"),
                "client_contact": created.get("client_contact"),
                "localite": created.get("localite"),
                "region": created.get("region"),
                "tonnage": created.get("tonnage"),
                "prix_chauffeur": created.get("prix_chauffeur"),
                "chauffeur": f"{created.get('chauffeur_prenom', '')} {created.get('chauffeur_nom', '')}".strip(),
                "plaque": created.get("chauffeur_plaque"),
                "pesage_entree": created.get("pesage_entree"),
                "pesage_sortie": created.get("pesage_sortie"),
                "date_chargement": created.get("date_chargement"),
                "heure_entree": created.get("heure_entree"),
                "heure_sortie": created.get("heure_sortie"),
                "statut": created.get("statut"),
            },
        )
        return jsonify(created), 201
    except Exception as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/ventes/<int:vente_id>", methods=["PATCH", "PUT"])
@api_write_required
def api_update_vente(vente_id: int):
    """Met à jour une fiche de livraison (statut ou champs complets)."""
    payload = request.get_json(silent=True) or {}
    try:
        before = engine.get_vente_by_id(vente_id)
        if request.method == "PATCH" and set(payload.keys()) == {"statut"}:
            statut = str(payload.get("statut") or "").strip()
            if not statut:
                return jsonify({"error": "Statut requis."}), 400
            updated = engine.update_vente_statut(vente_id, statut)
        else:
            updated = engine.update_vente(vente_id, payload)
        changes = _diff_records(
            before,
            updated,
            [
                "statut", "client_nom", "client_contact", "produit", "tonnage",
                "localite", "prix_chauffeur", "chauffeur_nom", "chauffeur_prenom",
                "chauffeur_tel", "chauffeur_plaque",
                "pesage_entree", "pesage_sortie", "date_chargement", "heure_entree", "heure_sortie",
                "notes",
            ],
        )
        _log_action(
            "UPDATE",
            "vente",
            updated.get("numero_fiche") or vente_id,
            f"{updated.get('numero_fiche')} — {updated.get('localite')}",
            {"changes": changes},
        )
        return jsonify(updated)
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/ventes/<int:vente_id>/fiche", methods=["GET"])
@login_required
def fiche_livraison_page(vente_id: int):
    """Affiche la fiche de livraison officielle imprimable / PDF."""
    try:
        fiche = engine.get_vente_by_id(vente_id)
    except KeyError:
        return redirect(url_for("index"))
    fiche["localite_receptionnaire"] = re.sub(
        r"\s*\(([^()]+)\)",
        r", \1",
        (fiche.get("localite") or "").strip(),
    )
    return render_template("fiche_livraison.html", fiche=fiche, user=_current_user())


@app.route("/api/ventes/<int:vente_id>", methods=["DELETE"])
@api_write_required
def api_delete_vente(vente_id: int):
    """Supprime une vente."""
    try:
        before = engine.get_vente_by_id(vente_id)
    except KeyError:
        return jsonify({"error": f"Vente #{vente_id} introuvable"}), 404
    if not engine.delete_vente(vente_id):
        return jsonify({"error": f"Vente #{vente_id} introuvable"}), 404
    _log_action(
        "DELETE",
        "vente",
        before.get("numero_fiche") or vente_id,
        f"{before.get('numero_fiche')} — {before.get('localite')}",
        {
            "supprime": {
                "numero_fiche": before.get("numero_fiche"),
                "client": before.get("client_nom"),
                "localite": before.get("localite"),
                "tonnage": before.get("tonnage"),
                "prix_chauffeur": before.get("prix_chauffeur"),
                "statut": before.get("statut"),
            }
        },
    )
    return jsonify({"deleted": vente_id})


@app.route("/api/ventes/export/csv", methods=["GET"])
@api_login_required
def api_export_ventes_csv():
    """Exporte les ventes en CSV."""
    return Response(
        engine.export_ventes_csv(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=ventes_livraisons.csv"},
    )


# ---------------- GESTION DES UTILISATEURS ----------------
@app.route("/api/users", methods=["GET"])
@api_admin_required
def api_list_users():
    return jsonify(engine.list_users())


@app.route("/api/users", methods=["POST"])
@api_admin_required
def api_create_user():
    payload = request.get_json(silent=True) or {}
    try:
        created = engine.create_user(
            email=payload.get("email", ""),
            full_name=payload.get("full_name", ""),
            role=payload.get("role", "transport_manager"),
            password=payload.get("password", ""),
        )
        _log_action(
            "CREATE",
            "utilisateur",
            created["id"],
            f"{created['full_name']} ({created['email']})",
            {"email": created["email"], "nom": created["full_name"], "role": created["role"]},
        )
        return jsonify(created), 201
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/users/<int:user_id>", methods=["PATCH", "PUT"])
@api_admin_required
def api_update_user(user_id: int):
    payload = request.get_json(silent=True) or {}
    current = _current_user()
    if current and int(current["id"]) == user_id and payload.get("is_active") is False:
        return jsonify({"error": "Impossible de désactiver votre propre compte connecté."}), 400
    try:
        before = engine.get_user_by_id(user_id)
        updated = engine.update_user(user_id, payload)
        changes = _diff_records(before, updated, ["email", "full_name", "role", "is_active"])
        if payload.get("password"):
            changes["mot_de_passe"] = {"avant": "••••••", "apres": "Modifié"}
        _log_action(
            "UPDATE",
            "utilisateur",
            user_id,
            f"{updated['full_name']} ({updated['email']})",
            {"changes": changes},
        )
        if current and int(current["id"]) == user_id:
            session["user"] = {
                "id": updated["id"],
                "email": updated["email"],
                "full_name": updated["full_name"],
                "role": updated["role"],
            }
        return jsonify(updated)
    except KeyError as exc:
        return jsonify({"error": str(exc)}), 404
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@app.route("/api/users/<int:user_id>", methods=["DELETE"])
@api_admin_required
def api_delete_user(user_id: int):
    current = _current_user()
    if current and int(current["id"]) == user_id:
        return jsonify({"error": "Impossible de supprimer votre propre compte connecté."}), 400
    try:
        before = engine.get_user_by_id(user_id)
    except KeyError:
        return jsonify({"error": f"Utilisateur #{user_id} introuvable"}), 404
    if not engine.delete_user(user_id):
        return jsonify({"error": f"Utilisateur #{user_id} introuvable"}), 404
    _log_action(
        "DELETE",
        "utilisateur",
        user_id,
        f"{before['full_name']} ({before['email']})",
        {"supprime": {"email": before["email"], "nom": before["full_name"], "role": before["role"]}},
    )
    return jsonify({"deleted": user_id})


# ---------------- JOURNAL D'AUDIT (SUPER ADMIN) ----------------
@app.route("/api/audit", methods=["GET"])
@api_admin_required
def api_list_audit():
    """Retourne le journal complet des actions de la plateforme."""
    return jsonify(
        engine.list_audit_logs(
            limit=request.args.get("limit", 250, type=int),
            action=request.args.get("action") or None,
            entity_type=request.args.get("entity_type") or None,
            search=request.args.get("q") or None,
        )
    )


@app.route("/api/audit/export/csv", methods=["GET"])
@api_admin_required
def api_export_audit_csv():
    """Exporte le journal d'audit en CSV."""
    csv_data = engine.export_audit_csv(
        action=request.args.get("action") or None,
        entity_type=request.args.get("entity_type") or None,
        search=request.args.get("q") or None,
    )
    return Response(
        csv_data,
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=journal_audit_evs.csv"},
    )


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5050"))
    app.run(host="127.0.0.1", port=port, debug=False)
