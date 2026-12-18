from sqlalchemy import Column, Integer, String, Text, Boolean, Float, DateTime
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.sql import func
from app.database import Base

class BGGAccessory(Base):
    __tablename__ = "bgg_accessories"

    id = Column(Integer, primary_key=True, index=True)
    bgg_id = Column(Integer, unique=True, index=True)
    name = Column(String)
    year_published = Column(Integer, nullable=True)
    image = Column(String, nullable=True)
    thumbnail = Column(String, nullable=True)
    description = Column(String, nullable=True)
    # Wydawcy po przecinku — zostaje dla starszych wersji aplikacji;
    # `publishers` (lista) jak w grach.
    publisher = Column(String, nullable=True)
    designers = Column(JSONB, nullable=True)
    artists = Column(JSONB, nullable=True)
    publishers = Column(JSONB, nullable=True)

    owned = Column(Boolean, default=False)
    preordered = Column(Boolean, default=False)
    wishlist = Column(Boolean, default=False)
    want_to_buy = Column(Boolean, default=False)
    want_to_play = Column(Boolean, default=False)
    want = Column(Boolean, default=False)
    for_trade = Column(Boolean, default=False)
    previously_owned = Column(Boolean, default=False)
    wishlist_priority = Column(Integer, nullable=True)

    num_plays = Column(Integer, default=0)
    my_rating = Column(Float, default=0)
    average_rating = Column(Float, default=0)
    bgg_rank = Column(Integer, default=0)

    # Wersja posiadanego egzemplarza (`collection&version=1`) — jak w grach.
    version_name = Column(String, nullable=True)
    version_languages = Column(String, nullable=True)

    # `lastmodified` pozycji w kolekcji BGG — zmiana = trzeba odświeżyć dane
    # prywatne. `details_fetched_at` — kiedy pobrano szczegóły z `thing`.
    last_modified = Column(String)
    details_fetched_at = Column(DateTime(timezone=False), nullable=True)
    # Kiedy dane akcesorium ostatnio się zmieniły — `/bgg_accessories/changes`.
    changed_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)

    # --- Dane zakupu z prywatnego API kolekcji BGG — te same pola co w grach ---
    purchase_price_paid = Column(Float, nullable=True)
    purchase_currency = Column(String, nullable=True)
    purchase_currency_source = Column(String, nullable=True)

    purchase_quantity = Column(Integer, nullable=True)
    purchase_acquisition_date = Column(DateTime, nullable=True)
    purchase_acquired_from = Column(String, nullable=True)
    purchase_private_comment = Column(Text, nullable=True)
