from __future__ import annotations

from .common import BaseGameService
from .gameplay import GameplayMixin
from .history import HistoryMixin
from .selection import SelectionMixin


class GameService(HistoryMixin, GameplayMixin, SelectionMixin, BaseGameService):
    pass


game_service = GameService()
