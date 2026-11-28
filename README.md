# ThyranCompress

ThyranCompress est une application de bureau Tkinter pour compresser des
fichiers texte, images, audio et vidéo dans un conteneur `.bin`.

L'interface regroupe les réglages en onglets **Général**, **Codecs**,
**Qualité** et **Vidéo**. La fenêtre entière défile avec la molette ou son
ascenseur latéral si tous les panneaux ne tiennent pas à l'écran. Le journal
dispose de son propre ascenseur ; la molette fait défiler le journal quand le
pointeur se trouve dessus, et la page dans les autres zones. La taille de la
fenêtre s'adapte à l'écran. L'interface utilise Tkinter/ttk et ne nécessite pas
de bibliothèque graphique ou d'icônes supplémentaire.

## Prérequis

- Python 3.10 ou plus récent.
- Tkinter, généralement fourni séparément par la distribution Linux.
- FFmpeg et FFprobe dans le `PATH` pour les traitements audio et vidéo. Les
  encodeurs disponibles dépendent de la compilation FFmpeg installée.

Sur Debian ou Ubuntu, les prérequis système peuvent être installés ainsi :

```bash
sudo apt install python3-tk ffmpeg
```

## Installation et lancement

Depuis la racine du projet, crée un environnement virtuel et installe les
dépendances Python :

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python exam.py
```

Sous Windows PowerShell, active l'environnement avec
`.venv\Scripts\Activate.ps1`, puis lance les mêmes commandes `pip` et
`python exam.py`. FFmpeg et FFprobe doivent aussi être installés et accessibles
dans le `PATH`.

## Mode d'emploi

1. Lance l'application avec `python exam.py`.
2. Choisis un fichier avec **Parcourir les fichiers** ou un dossier avec
   **Choisir un dossier**. Le traitement d'un dossier est récursif ; les
   fichiers `.bin` et le dossier de sortie `compresse_bin` sont ignorés.
3. Garde **Type : Auto** pour laisser l'application reconnaître le type à
   partir de l'extension.
4. Pour commencer, laisse **Adaptatif** coché. Pour une vidéo, conserve aussi
   les deux cases vidéo cochées (**Vidéo 2 passes** et **Test de mesure**). Règle
   la cible puis clique sur **Compresser -> .bin**.
5. Consulte le **Journal d'activité**. Utilise son ascenseur ou la molette
   quand le pointeur est dessus pour revoir les lignes précédentes. Utilise
   l'ascenseur de droite ou la molette ailleurs pour atteindre les autres
   sections de la fenêtre.
6. Un résultat est écrit à côté du fichier source sous la forme `nom.ext.bin`.
   En mode dossier, les résultats sont placés sous `compresse_bin`, en
   conservant l'arborescence.
7. Pour extraire une archive, clique sur **Restaurer / extraire un .bin…**.
   Les médias compressés avec perte sont extraits dans leur format de sortie ;
   les fichiers texte pris en charge sont restaurés sans perte.

Le fichier source n'est pas remplacé. Une nouvelle compression peut toutefois
écraser un `.bin` déjà présent au même emplacement.

### Options de compression

Les valeurs ci-dessous sont celles sélectionnées au démarrage :

| Option | Valeur initiale | Conseil |
| --- | --- | --- |
| **Type** | Auto | Laisse `Auto`, sauf si l'extension ne permet pas de reconnaître le contenu. |
| **Adaptatif** | Coché | À laisser coché pour essayer les codecs prévus pour le type détecté et choisir un résultat. Décoche-le pour imposer les réglages manuels. |
| **Cible (% orig.)** | 30 % | Taille visée pour les candidats, pas une garantie. Une cible plus basse peut réduire la qualité ; augmente-la si le résultat est trop dégradé ou si la cible n'est pas atteinte. |
| **Texte / Image / Audio / Vidéo** | xz / AVIF / Opus / H.265 | Ces choix servent surtout quand **Adaptatif** est décoché. |
| **Hauteur (manuel)** | source | En vidéo manuelle, garde `source` pour conserver la résolution ; une hauteur plus basse réduit généralement la taille et les détails. |
| **Débruitage (manuel)** | 0 | En vidéo manuelle, garde 0 si tu ne veux pas lisser l'image. |
| **PSNR audio min.** | 35 dB | Seuil affiché dans le bilan audio ; il ne force pas la sélection du codec. |
| **SSIM min.** | 0,95 | Seuil affiché dans le bilan image/vidéo ; il ne force pas la sélection du codec. |
| **Mesure vidéo** | 640x360 | Résolution de mesure du SSIM/PSNR, pas la résolution du fichier encodé. |
| **Audio vidéo** | 64 kb/s | Débit demandé pour la piste audio des vidéos qui en contiennent. |
| **Extrait présélection** | 10 s | Durée de l'extrait rapide utilisé par la recherche vidéo adaptative. `0` désactive cette présélection. |
| **Vidéo 2 passes** | Coché | À laisser coché pour l'encodage final des vidéos, pour mieux répartir le débit. N'a pas d'effet sur la présélection rapide et n'est pas utilisé par AV1. |
| **Test de mesure** | Coché | À laisser coché pour comparer la mesure vidéo sur un encodage quasi sans perte de 5 secondes. Désactive-le seulement pour éviter ce test supplémentaire. |

En mode adaptatif vidéo, l'application explore actuellement H.265 et AV1,
plusieurs hauteurs et deux niveaux de débruitage ; le choix **Vidéo**, la hauteur
et le débruitage manuels ne pilotent donc pas cette recherche. Pour utiliser le
codec et les options vidéo choisis dans l'interface, décoche **Adaptatif**.

Le journal indique séparément la taille du candidat et celle du `.bin` final :
l'en-tête du conteneur peut faire dépasser légèrement la cible. Les seuils SSIM
et PSNR sont informatifs : la sélection privilégie d'abord les candidats qui
respectent la cible de taille, puis les compare avec les métriques du type de
média. Vérifie le résultat et ajuste la cible selon tes priorités de taille et
de qualité.

### Dépendances facultatives

Le plugin JPEG-XL est installé avec les dépendances principales. Les modules
Brotli, LZ4 et scikit-image restent facultatifs :

```bash
python -m pip install brotli lz4 scikit-image
```

7-Zip est un programme externe facultatif : installe `7z`, `7zz` ou `7za` et
assure-toi que la commande est accessible dans le `PATH`. AVIF nécessite un
Pillow compilé avec son support AVIF ; la disponibilité des codecs audio/vidéo
dépend des encodeurs compilés avec FFmpeg.

## Algorithmes et codecs

Le projet configure et appelle les outils correspondants ; il ne réimplémente
pas leurs algorithmes de compression :

- XZ et Bzip2 utilisent les modules standard Python `lzma` et `bz2`.
- Brotli et LZ4 utilisent leurs bibliothèques Python facultatives.
- 7-Zip est appelé comme programme externe.
- Les codecs audio Opus, WMA, AC-3, DTS et AMR sont appelés via FFmpeg.
- AVIF, JPEG-XL et PNG-8 sont traités via Pillow et les encodeurs/plugins
  disponibles.
- H.265, AV1, VP9 et VP8 sont encodés via les encodeurs disponibles dans FFmpeg.
- DjVu n'est pas pris en charge.

Les réglages des codecs sont définis dans
`compression_app/domain/models.py`. Leur configuration et leurs appels se
trouvent principalement dans `compression_app/infrastructure/media_engine.py`.

## Architecture

- `compression_app/domain` : types, contrats de données et règles métier pures.
- `compression_app/application` : cas d'usage et interfaces des dépendances.
- `compression_app/infrastructure` : codecs, FFmpeg et lecture/écriture `.bin`.
- `compression_app/presentation` : interface Tkinter.
- `compression_app/bootstrap.py` : assemblage des dépendances et démarrage.
- `exam.py` : lanceur conservé pour compatibilité.

## Tests

Depuis la racine du projet :

```bash
python -m unittest discover -s tests -v
```
