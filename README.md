# Olympus_RS31H
Le Lecteur Olympus RS31H est un logiciel Windows conçu pour écouter des enregistrements audio (dictées, cours, réunions) et les retranscrire à l’écrit. Il se commande à la souris, au clavier ou, de préférence, avec le pédalier Olympus RS31H qui laisse les mains libres pour saisir le texte


# Dependances du Lecteur Olympus RS31H (v1.2.3)
# Installation : py -m pip install -r requirements.txt

pygame              # lecture audio
mutagen             # duree des fichiers audio
hidapi              # pedalier Olympus RS31H (module "hid")
tkinterdnd2         # glisser-deposer de fichiers
faster-whisper      # transcription hors ligne (installe aussi ctranslate2 et onnxruntime)
av                  # decodage audio (.m4a) - installe avec faster-whisper
pyinstaller>=6.0    # creation de l'executable
