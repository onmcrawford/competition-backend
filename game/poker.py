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
    amount: Optional[int] = None
    model_config = ConfigDict(extra="allow")


# TODO:
# - All in
# - folding


class Poker:
    def __init__(self) -> None:
        ### generic info
        self.name = "Poker"
        self.description = f"""
            <span class="text-danger">Foo baz bar special poker or something of that general nature</span>
        """
        self.minPlayers = 2
        self.maxPlayers = 10

        self.playerNames: dict[UUID, str] = {}
        self.UUIDs: list[UUID] = []
        self.turnNr = 0
        self.roomState: Literal["open", "closed", "running", "stopped"] = "closed"

        self._running = False
        self._task: asyncio.Task[None] | None = None
        self._sendQueue: asyncio.Queue[dict[Any, Any] | None] = asyncio.Queue()
        self._recvQueue: asyncio.Queue[dict[Any, Any]] = asyncio.Queue()
        # bit of an ugly hack, but it will work
        self.renewStateEvent = asyncio.Event()
        self.nextTurnEvent = asyncio.Event()

        ### game specific info
        self.deck: LifoQueue[str] = LifoQueue()
        ranks = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "K", "Q"]
        suits = ["D", "H", "C", "S"]  # diamonds, hearts, clubs and spades
        self.cards = [
            suit + rank for suit in suits for rank in ranks
        ]  # DA, D2, D3, ...

        self.communityCards: list[str] = []
        self.bank: dict[UUID, int] = {}
        self.bets: dict[UUID, int] = {}
        self.phase: Literal["betting"]
        self.genericState: list[str] = []  # generic state is community cards

        self.currentDealer: UUID
        self.playerCycle: deque[UUID]
        # most recent player to have raised
        self.latestRaise: tuple[int, UUID]

    def getState(self) -> dict[Any, Any]:
        return {
            "communityCards": self.genericState,
            "bets": {
                self.playerNames[playerID]: self.bets[playerID]
                for playerID in self.UUIDs
            },
            "phase": "betting",
        }

    def addPlayer(self, uuid: UUID, username: str):
        self.UUIDs.append(uuid)
        self.playerNames[uuid] = username
        self.bank[uuid] = 500
        self.bets[uuid] = 0

    def popPlayer(self, uuid: UUID) -> None:
        self.UUIDs.remove(uuid)
        self.playerNames.pop(uuid)

    def turnUUID(self) -> UUID:
        return self.playerCycle[0]

    def start(self) -> None:
        if len(self.UUIDs) < self.minPlayers:
            return

        # ignore if already running
        if self._task and not self._task.done():
            logger.error("Tried to run but already running")
            return
        # select dealer at random
        self.currentDealer = random.choice(self.UUIDs)

        # rotate the cycle
        self.playerCycle = deque(self.UUIDs)
        self.playerCycle.rotate(-self.playerCycle.index(self.currentDealer))

        # start the gameloop
        self._task = asyncio.create_task(self._gameLoop())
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
        # assume that there are enough players so this is not a problem
        while True:
            # first betting round
            self._shuffle()
            await self._singleRound()

            # pull the flop
            self.genericState.append(self.deck.get())
            self.genericState.append(self.deck.get())
            self.genericState.append(self.deck.get())
            await self._singleRound()

            # pull the turn
            self.genericState.append(self.deck.get())
            await self._singleRound()

            # pull the river
            self.genericState.append(self.deck.get())
            await self._singleRound()

            # TODO: actually decide the winner
            winner = random.choice(self.UUIDs)
            # dish out the chips
            self.bank[winner] += sum(self.bets.values())

    async def _singleRound(self) -> None:
        # the player that starts is to the left of the big blind, i.e. three places left of the dealer
        self.playerCycle.rotate(
            -self.playerCycle.index(self.currentDealer)
        )  # set dealer to begin
        self.playerCycle.rotate(3)  # rotate three places

        # if turn passes without raises, stop too
        self.latestRaise = (0, self.playerCycle[0])
        self.turnNr = 0
        while self.turnNr == 0 or self.latestRaise[1] != self.playerCycle[0]:
            self.nextTurnEvent.set()
            logger.info("set next turn event")
            await asyncio.sleep(3)
            logger.info("waiting for next packet")
            data = await self._recvQueue.get()
            try:
                msg = Message.model_validate(data)
            except ValidationError:
                await self._sendQueue.put(
                    {"type": "error", "errormessage": "Choice was not valid"}
                )
                continue
            print(msg)
            try:
                match msg.choice:
                    case "call":
                        await self._call()
                    case "check":
                        # TODO: investigate if this is allowed
                        await self._call()
                    case "raise":
                        if msg.amount is None:
                            await self._sendQueue.put(
                                {
                                    "type": "error",
                                    "errormessage": "Amount was not specified with raise.",
                                }
                            )
                            raise PokerError
                        await self._raise(msg.amount)
                    case "fold":
                        self._fold()
                    case "all in":
                        await self._allIn()
            except PokerError:
                continue
            # advance turn
            await self._sendQueue.put(
                {
                    "type": "info",
                    "msg": f"{msg.choice} OK",
                }
            )
            self.turnNr += 1
            self.playerCycle.rotate(1)
        logger.info("Done with turn")

    def _shuffle(self):
        self.communityCards = []
        self.genericState = []  # generic state is community cards

        # advance the dealer by one
        self.currentDealer = self.playerCycle[
            -self.playerCycle.index(self.currentDealer) + 1
        ]

        # set all bets back to zero and shuffle the deck
        self.bets = {k: 0 for k in self.bets}
        cardsLeft = self.cards.copy()
        for _ in self.cards:
            card = random.choice(cardsLeft)
            cardsLeft.remove(card)
            self.deck.put(card)

        print(self.playerCycle)
        print(self.currentDealer)
        print(self.deck)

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
        if self.bank[currentPlayer] < additionalBet:
            await self._sendQueue.put(
                {
                    "type": "error",
                    "errormessage": "Insufficient funds to call. You have thus folded.",
                }
            )
            self._fold()
            return
        # now we know it is legal, do it
        self.bank[currentPlayer] -= additionalBet  # subtract from bank
        self.bets[currentPlayer] += additionalBet  # put in the new bet

    async def _raise(self, amount: int):
        if amount < 10:
            await self._sendQueue.put(
                {
                    "type": "error",
                    "errormessage": "Amount provided is lower than minimum bet. You have thus folded.",
                }
            )
            self._fold()
            return
        # to raise, we need to make sure the new amount is higher
        currentPlayer = self.playerCycle[0]
        currentBet = self.bets[currentPlayer]
        previousBet = self.bets[self.playerCycle[-1]]

        # if the new bet is not higher than prev, fold
        if (currentBet + amount) < previousBet:
            await self._sendQueue.put(
                {
                    "type": "error",
                    "errormessage": "You have raised to an amount lower than required. You have thus folded.",
                }
            )
            self._fold()

        # if insufficient funds, fold too
        if (currentBet + amount) > self.bank[currentPlayer]:
            await self._sendQueue.put(
                {
                    "type": "error",
                    "errormessage": "The raise is lower than required. You have thus folded.",
                }
            )
            self._fold()

        # sufficient funds and the amount to get to is legal, so we can safely raise
        self.bank[currentPlayer] -= amount  # subtract from bank
        self.bets[currentPlayer] += amount  # put in the new bet

        # set the most recent bet as the current player
        self.latestRaise = (self.turnNr, currentPlayer)

    def _fold(self):
        # fold means that we remove them from the playercycle.
        self.playerCycle.popleft()

    async def _allIn(self):
        # shortcut for just raising with all you have
        bankAmount = self.bank[self.playerCycle[0]]
        await self._raise(bankAmount)


# compile time verification
_check: Game = Poker()
