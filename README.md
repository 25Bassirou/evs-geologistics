# Éléphant Vert Sénégal (EVS) — Plateforme WebSIG Transport & Tarification

À la demande de la direction d’**Éléphant Vert Sénégal (EVS)**, cette plateforme cartographique des zones de livraison et de tarification du transport facilite la planification et la gestion des déplacements des camions au départ de l’usine.

Elle permet au responsable du volet transport de visualiser les zones de desserte classées selon des intervalles de distance routière, d’analyser la couverture territoriale et de simuler/enregistrer les coûts de transport vers l’ensemble des localités desservies au Sénégal (`EPSG:32628` → `WGS84`).

## Fonctionnalités

- **Carte WebSIG multicouche (Leaflet + leaflet.heat)** : Usine EVS, Points de livraison (98+), Carte de chaleur (densité, pression tarifaire, volume des ventes), Zones tarifaires par intervalles de distance (11 zones), Concentration spatiale (20 km), Réseau routier DTGC (294 tronçons), Limites régionales (14), Limites départementales (46) et Chefs-lieux (14).
- **Planification & Simulateur de Tarif Camion** : calcul en temps réel par clic sur la carte ou sélection d’une localité (tarif/tonne, zone de desserte, distance usine EVS, route la plus proche, concentration spatiale) avec enregistrement direct en vente/devis.
- **Tableau de bord analytique (Chart.js)** : KPIs territoriaux, graphiques par région, tranche tarifaire, concentration spatiale, linéaire routier bitumé/non bitumé et milieu urbain/rural.
- **Gestion CRUD & Exports** : gestion des points de livraison et du journal des ventes (`ventes_livraisons`) dans PostgreSQL/PostGIS avec exports GeoJSON et CSV.

## Déploiement sur Railway

1. Provisionner un service **PostGIS** (`DATABASE_URL`).
2. Déployer le dépôt sur Railway (`railway.toml` / `Procfile` configurent Gunicorn automatiquement).
3. Au premier démarrage, `plateforme/init_postgis.py` crée les tables avec index `GIST` et importe automatiquement les couches GeoJSON.
