# -*- coding: utf-8 -*-
# Copyright (c) Patrice Branchereau - Pour AFPA, tous droits reserves.
#
# Telecharge les modeles de transcription pour les livrer avec le logiciel (usage hors ligne).
# A lancer UNE FOIS sur un PC AVEC acces internet (par exemple votre PC de developpement) :
#
#     py telecharger_modeles.py            -> telecharge le modele "small" (recommande, ~500 Mo)
#     py telecharger_modeles.py small base -> telecharge plusieurs modeles
#
# Les modeles sont ecrits dans le dossier "models" a cote de ce script.
# Copiez ensuite ce dossier "models" DANS le dossier du programme compile,
# a cote de OlympusAFPA.exe  (dist\OlympusAFPA\models\small\...).

import os
import sys

from faster_whisper.utils import download_model

TAILLES = {"tiny": "~75 Mo", "base": "~145 Mo", "small": "~500 Mo", "medium": "~1,5 Go"}

noms = sys.argv[1:] or ["small"]
here = os.path.dirname(os.path.abspath(__file__))

for nom in noms:
    if nom not in TAILLES:
        print(f"Modele inconnu : {nom} (choix : {', '.join(TAILLES)})")
        continue
    sortie = os.path.join(here, "models", nom)
    print(f"Telechargement du modele '{nom}' ({TAILLES[nom]}) vers {sortie} ...")
    download_model(nom, output_dir=sortie)
    ok = os.path.isfile(os.path.join(sortie, "model.bin"))
    print("  -> OK" if ok else "  -> ECHEC : model.bin absent")

print("Termine. Copiez le dossier 'models' a cote de OlympusAFPA.exe.")
