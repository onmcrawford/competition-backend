# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Otto Crawford

import logging
import random
from typing import Any, Literal, Optional
from pydantic import BaseModel, ConfigDict, ValidationError
from uuid import UUID
from game.models import Game
import asyncio
from queue import LifoQueue
from collections import deque

logger = logging.getLogger(__name__)

"""
Woop woop game layer
"""


class PokerError(Exception):
    pass


class Message(BaseModel):
    choice: Literal["fold", "check", "raise", "call", "all in"]
    amount: Optional[int]
    model_config = ConfigDict(extra="allow")


class Poker:
    def __init__(self) -> None:
        ### generic info
        self.name = "Poker"
        self.description = f"""
            <span class="text-danger">Foo baz bar special poker or something of that general nature</span>
        """
        self.minPlayers = 2

        self.genericState: list[str] = []
        self.playerNames: dict[UUID, str] = {}
        self.UUIDs: list[UUID] = []
        self.turnNr = 0
        self.roomState: Literal["open", "closed", "running", "stopped"] = "closed"

        self._running = False
        self._task = asyncio.create_task(self._gameLoop())
        self._sendQueue: asyncio.Queue[dict[Any, Any] | None] = asyncio.Queue()
        self._recvQueue: asyncio.Queue[dict[Any, Any]] = asyncio.Queue()
        # bit of an ugly hack, but it will work
        self.renewStateEvent = asyncio.Event()

        ### game specific info
        self.deck: LifoQueue[str] = LifoQueue()
        ranks = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "K", "Q"]
        suits = ["D", "H", "C", "S"]  # diamonds, hearts, clubs and spades
        self.cards = [
            suit + rank for suit in suits for rank in ranks
        ]  # DA, D2, D3, ...
        self._shuffle()

        self.communityCards: list[str] = []
        self.bank: dict[UUID, int] = {}
        self.bets: dict[UUID, int] = {}
        self.phase: Literal["betting"]

        self.currentDealer: UUID
        self.playerCycle: deque[UUID]

    def getState(self) -> dict[Any, Any]:
        return {
            "communityCards": self.communityCards,
            "bets": {
                self.playerNames[playerID]: self.bets[playerID]
                for playerID in self.UUIDs
            },
            "phase": "betting",
        }

    def addPlayer(self, uuid: UUID, username: str):
        self.UUIDs.append(uuid)
        self.playerNames[uuid] = username

    def popPlayer(self, uuid: UUID) -> None:
        self.UUIDs.remove(uuid)
        self.playerNames.pop(uuid)

    def turn(self):
        if len(self.playerNames) == 0:
            raise Exception("Error: no players, so cannot get turn.")
        return self.turnNr % len(self.playerNames)

    def turnUUID(self) -> UUID:
        if len(self.playerNames) == 0:
            raise Exception("Error: no players, so cannot get turn.")
        return self.UUIDs[self.turn()]

    def start(self) -> None:
        if len(self.UUIDs) < self.minPlayers:
            return

        # select dealer at random
        dealerIndex = random.randint(0, len(self.UUIDs))
        self.currentDealer = self.UUIDs[dealerIndex]

        # rotate the cycle
        self.playerCycle = deque(self.UUIDs)
        while self.playerCycle[0] != self.currentDealer:
            self.playerCycle.rotate(1)

        self.roomState = "running"

    def stop(self) -> None:
        self.roomState = "stopped"
        if self._task:
            self._task.cancel()

    def open(self) -> None:
        self.roomState = "open"

    def close(self) -> None:
        self.roomState = "closed"

    def reset(self) -> None:
        self.roomState = "closed"

    def getScreen(self) -> list[dict[str, Any]]:
        return [{"tmp": "unkown"}]

    async def parseMessage(self, data: dict[str, Any]) -> dict[str, Any] | None:
        await self._recvQueue.put(data)
        return await self._sendQueue.get()

    async def _gameLoop(self) -> None:
        # look at which turn it is
        # main game loop
        while True:
            # next turn

            data = await self._recvQueue.get()
            try:
                msg = Message.model_validate(data)
            except ValidationError:
                await self._sendQueue.put(
                    {"type": "error", "errormessage": "Choice was not valid"}
                )
                continue
            try:
                match msg.choice:
                    case "call":
                        ...
                    case "check":
                        ...
                    case "raise":
                        if msg.amount is None:
                            await self._sendQueue.put(
                                {
                                    "type": "error",
                                    "errormessage": "Amount was not specified with raise.",
                                }
                            )
                            raise PokerError
                        self._raise(msg.amount)
                    case "fold":
                        ...
                    case "all in":
                        ...
            except PokerError:
                continue
            # advance turn
            self.turnNr += 1
            self.playerCycle.rotate(1)

    def _shuffle(self):
        cardsLeft = self.cards
        for _ in self.cards:
            card = random.choice(cardsLeft)
            cardsLeft.remove(card)
            self.deck.put(card)

    async def _call(self):
        currentPlayer = self.playerCycle[0]
        currentBet = self.bets[currentPlayer]
        # call means: to the same amount as previous user.
        previousBet = self.bets[self.playerCycle[-1]]
        additionalBet = previousBet - currentBet
        if additionalBet == 0:
            # we check ...?
            pass

        # increase bet and decrease bank. Only legal if bank contains enough. Otherwise, fold.
        if not self.bank[currentPlayer] < additionalBet:
            await self._sendQueue.put(
                {
                    "type": "error",
                    "errormessage": "Insufficient funds to call. You have thus folded.",
                }
            )
            self._fold()
        # now we know it is legal, do it
        self.bank[currentPlayer] -= additionalBet  # subtract from bank
        self.bets[currentPlayer] += additionalBet  # put in the new bet

    def _raise(self, amount: int): ...

    def _fold(self): ...

    def _allIn(self): ...


# compile time verification
_check: Game = Poker()
