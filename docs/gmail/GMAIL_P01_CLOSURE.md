# GMAIL-P0.1 - Clôture expérimentale

[Français](GMAIL_P01_CLOSURE.md) | [English](GMAIL_P01_CLOSURE.en.md)

Date : 2026-12-09

## Verdict : PASS synthétique

- Tests Photos : 50 PASS.
- Tests Gmail : 118 PASS, aucun SKIP.
- Régressions R1 à R5 corrigées.
- A12 : PASS, RSS maximale de 65 000 Kio.
- A9 : reconstruction et lecture indépendante validées.
- Client opérateur : Thunderbird (Non vérifiée / Not verified).
- Pièce jointe restaurée : bytes.bin, 279 octets.
- SHA-256 attendu et obtenu : c4f455ba3bc42b5a57ca3e4b5eb66e51a6a5b6889103b1c28d619ee458835ef3

L'ouverture depuis un chemin réseau WSL affichait une
fenêtre vide. La copie locale Windows a résolu le problème
sans modification de l'EML.

Cette note lève le NO-GO historique relatif à A9.
Elle ne constitue pas une qualification du Takeout réel.

Limites restantes : profil d'extraction à pérenniser,
coût des réimports, limites de cardinalité, durabilité
électrique et systèmes de fichiers Windows non qualifiés.

Décision : GO CI-P0, puis qualification Takeout réel.
