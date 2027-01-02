# SPDX-License-Identifier: GPL-3.0-or-later
"""What differs between the supported games.

Layout tokens are explained in buffers.py. The first layout per stride is the most
common one in the game's own meshes (counted over the public asset dumps); the
others are only used when the hash database or the data says so.
"""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Game:
    key: str
    label: str
    marker: str                    # namespace of the game's importer in mod inis
    family: str = "xxmi"           # "xxmi" | "wwmi" | "efmi": how buffers are organised
    y_up: bool = False             # XXMI Tools rotates these when importing
    texcoord: dict = field(default_factory=dict)   # stride -> layouts of Texcoord.buf
    vertex: dict = field(default_factory=dict)     # stride -> layouts of a lone Position.buf


# Weapons and props without bones keep every field in one buffer
_STATIC = {
    24: ["P8 N4 C4 T4 T4", "P8 N4 C4 T4 T4U", "P8 N4 T4 T4U G4", "P8 N4 C4 T4 G4", "P8 N4 T4 T4 G4U"],
    28: ["P8 N4 C4 T4 T4 G4", "P8 N4 C4 T4 T4 G4U", "P8 N4 C4 T4 T4U G4", "P8 N4U C4 T4 T4 G4U",
         "P12 N12 G4U"],
    36: ["P12 N12 C4 T8"],
    40: ["P12 N12 G4U C4 T8", "P12 N12 G16", "P12 N12 C4 T4 T4U G4U"],
    44: ["P12 N12 G16 C4"],
    48: ["P12 N12 G4U C4 T8 T8", "P12 N12 G16 T8"],
    52: ["P12 N12 G16 C4 T8"],
    60: ["P12 N12 G16 C4 T8 T8"],
}
_FLOAT_UVS = {
    8: ["T8", "C4 T4"], 12: ["C4 T8"], 16: ["T8 T8"], 20: ["C4 T8 T8"], 24: ["T8 T8 T8"],
    28: ["C4 T8 T8 T8"], 36: ["C4 T8 T8 T8 T8"],
}

GAMES = {g.key: g for g in (
    Game("zzz", "Zenless Zone Zero", "zzmi", texcoord={
        4: ["T4"],
        8: ["C4 T4"],
        12: ["C4 T4 T4", "C4 T8"],
        16: ["C4 T4 T8", "C4 T8 T4"],
        20: ["C4 T4 T8 T4", "C4 T8 T4 T4", "C4 T8 T8"],
        24: ["C4 T4 T8 T4 T4", "C4 T8 T4 T8"],
        28: ["C4 T8 T8 T8"],
        32: ["C4 T4 T8 T4 T4 T4 T4", "C16 T4 T8 T4"],
        36: ["C4 T8 T8 T8 T8", "C16 T4 T8 T4 T4"],
        44: ["C4 T8 T8 T8 T8 T8"],
        52: ["C4 T8 T8 T8 T8 T8 T8"],
    }, vertex={40: ["P12 N12 G16"]}),
    Game("gi", "Genshin Impact", "gimi", y_up=True, texcoord=_FLOAT_UVS, vertex=_STATIC),
    Game("sr", "Honkai: Star Rail", "srmi", y_up=True, texcoord={
        4: ["T4"],
        8: ["C4 T4", "T8"],
        12: ["C4 T4 T4", "C4 T8"],
        16: ["C4 T4 T4 T4", "T8 T8"],
        20: ["C4 T8 T8", "C4 T4 T4 T4 T4"],
        28: ["C4 T8 T8 T8"],
    }, vertex=_STATIC),
    Game("hi3", "Honkai Impact 3rd", "himi", y_up=True, texcoord=_FLOAT_UVS, vertex=_STATIC),
    Game("ww", "Wuthering Waves", "wwmi", family="wwmi"),
    Game("ef", "Arknights: Endfield", "efmi", family="efmi"),
)}
