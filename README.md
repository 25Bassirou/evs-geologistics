# EVS GeoLogistics — Plateforme WebSIG & Tarification (Sénégal)

Plateforme cartographique et logistique connectée à **PostgreSQL / PostGIS**, construite autour du Site EVS et des couches géographiques du Sénégal (`EPSG:32628` → `WGS84`).

## Fonctionnalités

- **Carte WebSIG multicouche (Leaflet + leaflet.heat)** : Site EVS, Points de livraison (98+), Carte de chaleur (densité, pression tarifaire, volume des ventes), Zones tarifaires (11 zones), Concentration spatiale (20 km), Réseau routier DTGC (294 tronçons), Limites régionales (14), Limites départementales (46) et Chefs-lieux (14).
- **Simulateur de tarif en temps réel** : calcul par clic sur la carte ou sélection d'une localité (tarif/tonne, zone tarifaire, distance Site EVS, route la plus proche, concentration spatiale) avec enregistrement direct en vente/devis.
- **Tableau de bord analytique (Chart.js)** : KPIs territoriaux, graphiques par région, tranche tarifaire, concentration spatiale, linéaire routier bitumé/non bitumé et milieu urbain/rural.
- **Gestion CRUD & Exports** : gestion des points de livraison et du journal des ventes (`ventes_livraisons`) dans PostgreSQL/PostGIS avec exports GeoJSON et CSV.

## Déploiement sur Railway

1. Provisionner un service **PostGIS** (`DATABASE_URL`).
2. Déployer le dépôt sur Railway (`railway.toml` / `Procfile` configurent Gunicorn automatiquement).
3. Au premier démarrage, `plateforme/init_postgis.py` crée les tables avec index `GIST` et importe automatiquement les couches GeoJSON.
