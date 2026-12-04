"""The video's YouTube title and description, from a bank of phrases with the POV player's name."""

import random
from collections.abc import Callable, Collection, Sequence

from errors import MetadataFailed

# YouTube's limit, which the DB checks too.
MAX_TITLE_LENGTH = 100
# Added to a title when it still fits in MAX_TITLE_LENGTH.
TITLE_TAG = " | Rocket League competitivo de alto nivel"
# Each phrase has the name once. Without the name, a phrase is at most 36 characters, so the tag fits with names of up
# to 22 characters: every Epic, PlayStation and Xbox name, and most Steam names.
TITLE_PHRASES = (
    "{name} dominando SSL, no tiene comparación",
    "Así juega un PRO en SSL: {name}",
    "{name} en otro nivel: POV de un SSL",
    "POV: juegas como {name} en SSL",
    "{name} hace ver fácil el SSL",
    "Nadie puede parar a {name} en SSL",
    "{name} humillando en SSL",
    "El nivel de {name} es de otro planeta",
    "{name}: mecánicas de PRO en SSL",
    "Así se juega en SSL, por {name}",
    "{name} no tiene rival en SSL",
    "Aprende de los mejores: {name} en SSL",
    "Lo que hace {name} en SSL es ilegal",
    "{name} demuestra por qué es PRO",
    "Juega como un PRO: POV de {name}",
    "{name} en SSL: puro nivel PRO",
    "La clase magistral de {name} en SSL",
    "{name} rompiendo el ranked en SSL",
    "Así de bueno es {name} en SSL",
    "{name} no perdona en SSL",
    "El POV de {name} que todo SSL debe ver",
    "{name} juega a otro ritmo en SSL",
    "Velocidad de PRO: {name} en SSL",
    "{name} haciendo magia en SSL",
    "Un PRO en ranked: {name} lo destroza",
    "{name} y el control total del balón",
    "¿Cómo juega {name} en SSL? Así",
    "{name} enseñando cómo se juega en SSL",
    "Esto es SSL de verdad: {name}",
    "El ranked de {name}: nivel PRO puro",
    "{name} sin piedad en el ranked 2v2",
    "{name}, el SSL que todos quieren ser",
    "Mira jugar a {name}: así es un PRO",
    "{name} lleva el ranked a otro nivel",
    "Nivel SSL desbloqueado: {name}",
    "Partida de {name} en SSL: imperdible",
    "{name} jugando como si fuera fácil",
    "Puro talento: {name} en SSL",
    "{name} manda en el lobby de SSL",
    "Cuando un PRO juega ranked: {name}",
)
DESCRIPTION = (
    "Rocket League de alto nivel.\n"
    "\n"
    "Si te gustó la jugada, dale like 👍 y suscríbete 🔔 para ver más partidas de pros y SSL todos los días."
)


def clean_name(name: str) -> str:
    """The player's name as titles can show it: YouTube does not allow < or > in a title, and runs of spaces are
    squeezed into one."""
    cleaned = " ".join(name.replace("<", "").replace(">", "").split())
    if not cleaned:
        raise MetadataFailed(f"The POV player's name {name!r} has nothing a title can show.")
    return cleaned


def choose_title(name: str, used_titles: Collection[str],
                 choose: Callable[[Sequence[str]], str] = random.choice) -> str:
    """A title for a video of `name`: a phrase with the name, then TITLE_TAG if it still fits.

    A phrase already used for `name` is only chosen again once every phrase has been, so the player's videos do not
    share a title.
    """
    titles = [title for title in (phrase.format(name=name) for phrase in TITLE_PHRASES) if len(title) <= MAX_TITLE_LENGTH]
    if not titles:
        raise MetadataFailed(f"The POV player's name {name!r} is too long for any title.")
    used = {title.removesuffix(TITLE_TAG) for title in used_titles}
    title = choose([title for title in titles if title not in used] or titles)
    tagged = title + TITLE_TAG
    return tagged if len(tagged) <= MAX_TITLE_LENGTH else title
