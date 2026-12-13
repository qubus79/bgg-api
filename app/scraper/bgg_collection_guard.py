"""Bezpiecznik pełnej listy kolekcji BGG (gry i akcesoria).

Pełny sync kasuje z bazy wszystko, czego nie ma w odpowiedzi BGG. Tabelę
`bgg_collection` czyta też sleeves-api i kasuje koszulki gier, których w niej
nie ma — więc błędna albo obcięta odpowiedź BGG oznaczałaby nieodwracalną
utratę danych użytkownika w dwóch serwisach.

Dlatego usuwamy tylko na podstawie kompletnej, poprawnej odpowiedzi:
- korzeń `<items>` (BGG potrafi oddać HTTP 200 z `<errors>` albo `<message>`),
- liczba `<item>` równa zadeklarowanemu `totalitems`,
- niepusta lista, gdy baza nie jest pusta.
Inaczej wyjątek — zadanie kończy się `failed`, a tabela zostaje bez zmian.
"""

import xml.etree.ElementTree as ET

from app.utils.convert import to_int


class IncompleteCollectionError(RuntimeError):
    """Odpowiedź BGG nie nadaje się do pełnego syncu (bez zmian w bazie)."""


def check_full_collection(root: ET.Element, known_count: int, what: str) -> None:
    if root.tag != "items":
        message = " ".join(text.strip() for text in root.itertext() if text.strip())
        raise IncompleteCollectionError(
            f"BGG nie oddał listy {what} (<{root.tag}>{': ' + message[:200] if message else ''}) "
            "— baza bez zmian."
        )

    items = len(root.findall("item"))
    declared = to_int(root.get("totalitems"))
    if declared is None:
        raise IncompleteCollectionError(
            f"Lista {what} bez totalitems — nie da się sprawdzić kompletności, baza bez zmian."
        )
    if items != declared:
        raise IncompleteCollectionError(
            f"Lista {what} obcięta: {items} z {declared} pozycji — baza bez zmian."
        )
    if items == 0 and known_count > 0:
        raise IncompleteCollectionError(
            f"BGG oddał pustą listę {what} przy {known_count} pozycjach w bazie — baza bez zmian."
        )
