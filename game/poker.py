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
# - Same score, tie
# - make new list of active, i.e. non bust players
# - fix player and playerID inconsistent naming
# - init attributes to None
# - make all class attributes an SQL thing
# - del sometimes try to delete something that doesn't exist (playerCycle?)
# - let kicking someone renew the state
# - if someone has bank at zero and lost, kick them at once
# - see if message sending, receiving and parsing can be done assymetrically
# - Allow players to request the possibility, like "try checking"


def cardToUnicode(card: str) -> str:
    """Turns card into an html representation

    Args:
        card (str): Suit followed by rank, like "D4" or "SK"

    Returns:
        str: icon wrapped in span tag representing the colour
    """
    offsets: dict[str, int] = dict(
        zip("A 2 3 4 5 6 7 8 9 10 J Q K".split(), [*range(1, 12), 13, 14])
    )
    # Spades, Hearts, Diamonds, Clubs
    suit = "SHDC".index(card[0])
    suitColours = (
        "card-suit black",
        "card-suit red",
        "card-suit red",
        "card-suit black",
    )
    icon = chr(0x1F0A0 + suit * 16 + offsets[card[1:]])
    return f"<span class='{suitColours[suit]}'>{icon}</span>"


def _rankHand(hand: tuple[str, str], community: list[str]) -> tuple[int, str]:
    ranks = ["2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A"]
    suits = ["D", "H", "C", "S"]  # diamonds, hearts, clubs and spades
    # [("A", "10"), ...]
    cards = [(card[0], card[1:]) for card in (list(hand) + community)]
    precedence = 0

    # if one is four, we have a four of a kind. If one is three, etc.
    rankHistogram: dict[str, int] = {rank: 0 for rank in ranks}
    for card in cards:
        rankHistogram[card[1]] += 1

    def royalFlush() -> bool:
        # all royal flushes have the same precedence
        # check all aces
        aces: list[tuple[str, str]] = []
        for card in cards:
            if card[1] == "A":
                aces.append(card)
        # now for all aces, see if we can find a king, queen, jack, 10 of the same suit
        for ace in aces:
            if (
                (ace[0], "K") in cards
                and (ace[0], "Q") in cards
                and (ace[0], "J") in cards
                and (ace[0], "10") in cards
            ):
                return True
        return False

    def straightFlush() -> bool:
        # find if a flush can be found and if a straight can be found
        if straight() and flush():
            return flush()  # call this as last so that flush sets precedence
        return False

    def fourOfAKind() -> bool:
        # now find if one is four
        for rank in rankHistogram:
            if rankHistogram[rank] == 4:
                nonlocal precedence
                kicker = max(
                    (ranks.index(c[1]) for c in cards if c[1] != rank), default=0
                )
                precedence = ranks.index(rank) * 15 + kicker
                return True
        return False

    def fullHouse() -> bool:
        # first determine the three of a kind
        tripleRank = None
        doubleRank = None
        for rank in rankHistogram:
            if rankHistogram[rank] == 3:
                if tripleRank is not None:
                    doubleRank = tripleRank
                tripleRank = ranks.index(rank)
            if rankHistogram[rank] == 2 or (
                rankHistogram[rank] == 3 and ranks.index(rank) != tripleRank
            ):
                doubleRank = ranks.index(rank)
        if doubleRank is not None and tripleRank is not None:
            nonlocal precedence
            precedence = tripleRank * 15 + doubleRank
            return True
        return False

    def flush() -> bool:
        suitHistogram: list[list[int]] = [[], [], [], []]
        for card in cards:
            # add the value of the card to its suit
            suitHistogram[suits.index(card[0])].append(ranks.index(card[1]))
        for suitCards in suitHistogram:
            if len(suitCards) >= 5:
                highestFive = sorted(suitCards, reverse=True)
                nonlocal precedence
                precedence = sum(1 << rank for rank in highestFive[:5])
                return True
        return False

    def straight() -> bool:
        nonlocal precedence

        values = {ranks.index(card[1]) for card in cards}

        # Check ordinary straights, from highest to lowest.
        for high in range(12, 3, -1):
            if all(high - i in values for i in range(5)):
                precedence = high
                return True

        # Ace-low straight: A, 2, 3, 4, 5.
        if {12, 0, 1, 2, 3}.issubset(values):
            precedence = 3
            return True

        return False

    def threeOfAKind() -> bool:
        nonlocal precedence

        triples = [
            ranks.index(rank) for rank, count in rankHistogram.items() if count >= 3
        ]

        if not triples:
            return False

        tripleRank = max(triples)

        kickers = sorted(
            [
                ranks.index(card[1])
                for card in cards
                if ranks.index(card[1]) != tripleRank
            ],
            reverse=True,
        )

        first, second = (kickers + [0, 0])[:2]
        precedence = tripleRank * 225 + first * 15 + second

        return True

    def twoPair() -> bool:
        nonlocal precedence

        pairs = sorted(
            [
                ranks.index(rank)
                for rank, count in rankHistogram.items()
                if count >= 2
            ],
            reverse=True,
        )

        if len(pairs) < 2:
            return False

        highPair, lowPair = pairs[:2]

        kicker = max(
            (
                ranks.index(card[1])
                for card in cards
                if ranks.index(card[1]) not in (highPair, lowPair)
            ),
            default=0,
        )

        precedence = highPair * 225 + lowPair * 15 + kicker

        return True

    def pair() -> bool:
        nonlocal precedence
        pairs = [ranks.index(r) for r, count in rankHistogram.items() if count >= 2]
        if not pairs:
            return False

        pairRank = max(pairs)
        kickers = sorted(
            (
                ranks.index(card[1])
                for card in cards
                if ranks.index(card[1]) != pairRank
            ),
            reverse=True,
        )[:3]
        kickers += [0] * (3 - len(kickers))

        precedence = (
            pairRank * 14**3 + kickers[0] * 14**2 + kickers[1] * 14 + kickers[2]
        )

        return True

    if royalFlush():
        value = 90000
        category = "Royal Flush"
    elif straightFlush():
        value = 80000
        category = "Straight Flush"
    elif fourOfAKind():
        value = 70000
        category = "Four of a Kind"
    elif fullHouse():
        category = "Full House"
        value = 60000
    elif flush():
        category = "Flush"
        value = 50000
    elif straight():
        category = "Straight"
        value = 40000
    elif threeOfAKind():
        category = "Three of a Kind"
        value = 30000
    elif twoPair():
        category = "Two Pair"
        value = 20000
    elif pair():
        category = "Pair"
        value = 10000
    else:
        category = "High Card"
        value = 00000
        precedence = sum(
            1 << r
            for r in sorted((ranks.index(c[1]) for c in cards), reverse=True)[:5]
        )
    return ((value + precedence), category)


class Poker:
    def __init__(self, **kwargs: bool) -> None:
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
        self.notices: deque[str] = deque(maxlen=10)

        # bit of an ugly hack, but it will work
        self.renewStateEvent = asyncio.Event()
        self.nextTurnEvent = asyncio.Event()
        self.waitForSignals: bool = kwargs.get("waitForSignals", False)
        if self.waitForSignals:
            self.continueEvent = asyncio.Event()

        ### game specific info
        self.deck: LifoQueue[str] = LifoQueue()
        ranks = ["A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "K", "Q"]
        suits = ["D", "H", "C", "S"]  # diamonds, hearts, clubs and spades
        self.cards = [
            suit + rank for suit in suits for rank in ranks
        ]  # DA, D2, D3, ...
        self.hands: dict[UUID, tuple[str, str] | None] = {}

        self.bank: dict[UUID, int] = {}
        self.bets: dict[UUID, int] = {}
        self.phase: Literal["betting"]
        self.genericState: list[str] = []  # generic state is community cards
        self.actionsOwed: set[UUID] = set()
        self.allInPlayers: set[UUID] = set()
        self.winnings: dict[UUID, int] | None = None

        self.currentDealer: UUID
        self.playerCycle: deque[UUID]

        self._smallBlind = 10
        self._bigBlind = 15
        self._delay = 0
        self._smallBlindID: UUID | None = None
        self._bigBlindID: UUID | None = None

        self._finalHands: list[tuple[int, str, UUID]] | None = (
            None  # sorted in order of highest to lowest score
        )

    def getState(self) -> dict[Any, Any]:
        return {
            "communityCards": self.genericState,
            "bets": {
                self.playerNames[playerID]: self.bets[playerID]
                for playerID in self.bank.keys()
            },
            "phase": "betting",
        }

    def addPlayer(self, uuid: UUID, username: str):
        self.UUIDs.append(uuid)
        self.playerNames[uuid] = username
        self.bank[uuid] = 500
        self.bets[uuid] = 0
        self.hands[uuid] = None
        self.renewStateEvent.set()

    def popPlayer(self, uuid: UUID) -> None:
        self.UUIDs.remove(uuid)
        self.playerNames.pop(uuid)
        self.bank.pop(uuid)
        self.bets.pop(uuid)
        self.hands.pop(uuid)
        if hasattr(self, "playerCycle"):
            if uuid in self.playerCycle:
                self.playerCycle.remove(uuid)

    def turnUUID(self) -> UUID:
        return self.playerCycle[0]

    def getStateForPlayers(self, player: UUID) -> dict[str, Any]:
        return {
            "community": self.genericState,
            "hand": self.hands[player],
            "bets": {self.playerNames[user]: self.bets[user] for user in self.bets},
            "pot": sum(self.bets.values()),
        }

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
        self.hands = {uuid: None for uuid in self.UUIDs}

        self.bank = {uuid: 500 for uuid in self.UUIDs}
        self.bets = {uuid: 0 for uuid in self.UUIDs}
        self.genericState = []
        self.actionsOwed = set()
        self.allInPlayers = set()

        self._smallBlindID = None
        self._bigBlindID = None

        self._finalHands = None

        self.notices.clear()

        self.winnings = None

        if hasattr(self, "playerCycle"):
            del self.playerCycle
        if hasattr(self, "currentDealer"):
            del self.currentDealer

        self.renewStateEvent.set()

    def getScreen(self) -> list[dict[str, Any]]:
        screen: list[dict[str, Any]] = []
        # put in general info
        cardsAsStrings = ""
        for i in range(5):
            if i < len(self.genericState):
                cardsAsStrings += cardToUnicode(self.genericState[i])
            else:
                cardsAsStrings += "<span class='card-suit mystery'>\U0001f0a0</span>"
        cardsAsStrings = "<span class='card-hand'>" + cardsAsStrings + "</span>"
        screen.append(
            {
                "id": 0,
                "title": "total",
                "description": (
                    f"bets: {sum(self.bets.values())}<br>{cardsAsStrings}"
                ),
                "category": "testing",
                "borderstyle": "danger",
            }
        )

        for notice in reversed(self.notices):
            screen[0]["description"] += f"<br>{notice}"

        # small blind playerID, which is the next player over from the dealer
        for i, playerID in enumerate(self.bank.keys()):
            ### Badges
            badges: list[dict[str, str]] = []
            if playerID == getattr(self, "currentDealer", lambda: None):
                badges.append({"type": "secondary", "text": "Dealer"})
            if playerID == self._smallBlindID:
                badges.append({"type": "warning", "text": "Small Blind"})
            if playerID == self._bigBlindID:
                badges.append({"type": "danger", "text": "Big Blind"})
            if self._finalHands is not None:
                finalHandsAsDict = {u: (v, s) for v, s, u in self._finalHands}
                if playerID in finalHandsAsDict:
                    badges.append(
                        {"type": "accent", "text": finalHandsAsDict[playerID][1]}
                    )

            ### Border
            # check to see if this is sufficient to guarantee that playerCycle[0] exists
            border = "secondary"
            if (
                self._finalHands is None
                and getattr(self, "playerCycle", None)
                and playerID == self.playerCycle[0]
            ):  # if it is this players turn and there is no winner yet
                border = "primary"
            if playerID in self.allInPlayers:
                badges.append({"type": "info", "text": "All in"})
            elif hasattr(self, "playerCycle") and playerID not in self.playerCycle:
                border = "dark"
                badges.append({"type": "light", "text": "Folded"})
            if (
                self._finalHands is not None and playerID == self._finalHands[0][2]
            ):  # if this player has won
                border = "success"
            ### Text
            description = (
                f"bank: {self.bank[playerID]}<br>bet: {self.bets[playerID]}"
            )
            if playerID in self.hands:
                hand = self.hands[playerID]
                if hand is not None:
                    description += (
                        "<br>"
                        + "<span class='card-hand'>"
                        + " ".join([cardToUnicode(hand[0]), cardToUnicode(hand[1])])
                        + "</span>"
                    )
            if self._finalHands is not None and self.winnings is not None:
                finalHandsAsDict = {u: (v, s) for v, s, u in self._finalHands}
                if playerID in self.winnings:
                    description += f"<p class='lead'>{self.winnings[playerID]}</p>"

            card: dict[str, Any] = {
                "id": i + 1,
                "number": list(self.bank).index(playerID) + 1,
                "title": self.playerNames[playerID],
                "description": description,
                "badges": badges,
                "borderstyle": border,
            }
            screen.append(card)
        return screen

    async def parseMessage(self, data: dict[str, Any]) -> dict[str, Any] | None:
        logger.info("Received move: %s", data)
        await self._recvQueue.put(data)
        return await self._sendQueue.get()

    async def _gameLoop(self) -> None:
        # assume that there are enough players so this is not a problem
        while True:
            # reset the players
            self.playerCycle = deque(self.bank.keys())
            self.playerCycle.rotate(-self.playerCycle.index(self.currentDealer))
            self._finalHands = None
            self.winnings = None
            self._shuffle()

            # first betting round
            await self._blinds()
            if self.roomState == "stopped":
                self.renewStateEvent.set()
                return
            self.renewStateEvent.set()
            assert self._bigBlindID is not None
            await self._singleRound(self._bigBlindID)

            # pull the flop
            self.genericState.append(self.deck.get())
            self.genericState.append(self.deck.get())
            self.genericState.append(self.deck.get())
            await self._singleRound(self.currentDealer)

            # pull the turn
            self.genericState.append(self.deck.get())
            await self._singleRound(self.currentDealer)

            # pull the river
            self.genericState.append(self.deck.get())
            await self._singleRound(self.currentDealer)

            # decide the winner
            unsortedHands = self._findWinner()
            self._finalHands = sorted(
                unsortedHands, key=lambda x: x[0], reverse=True
            )
            self.renewStateEvent.set()
            await asyncio.sleep(self._delay)
            if self.waitForSignals:
                await self.continueEvent.wait()
                self.continueEvent.clear()
            # dish out the chips
            self.winnings = self._awardWinnigs(self._finalHands)
            for win in self.winnings.items():
                self.bets[win[0]] = 0  # set the bets back to zero
                self.bank[win[0]] += win[1]  # add winnings to player

            # give a moment to wait
            self.renewStateEvent.set()
            await asyncio.sleep(self._delay)
            if self.waitForSignals:
                await self.continueEvent.wait()
                self.continueEvent.clear()
            # TODO: wait for a signal from admin dashboard

    async def _singleRound(self, after: UUID) -> None:
        # the player that starts is to the left of the big blind, i.e. three places left of the dealer
        if not self.playerCycle:
            return
        assert self._bigBlindID is not None
        seats = list(self.bank.keys())
        # left of the big bland preflop, otherwise left of dealer
        startPlayer = seats[(seats.index(after) + 1) % len(seats)]
        while startPlayer not in self.playerCycle:
            startPlayer = seats[(seats.index(startPlayer) + 1) % len(seats)]
        self.playerCycle.rotate(-self.playerCycle.index(startPlayer))

        # at the start of the round, all players in the game owe a move
        self.actionsOwed = set(self.playerCycle) - self.allInPlayers

        while self.actionsOwed and self._bettingOpen():
            self.actionsOwed &= set(self.playerCycle)
            if not self.actionsOwed:
                break
            while self.playerCycle[0] not in self.actionsOwed:
                self.playerCycle.rotate(-1)
            player = self.playerCycle[0]
            await asyncio.sleep(self._delay)
            if self.waitForSignals:
                await self.continueEvent.wait()
                self.continueEvent.clear()
            self.nextTurnEvent.set()
            data = await self._recvQueue.get()
            try:
                msg = Message.model_validate(data)
                choice = msg.choice
                match choice:
                    case "call":
                        await self._call()
                    case "check":
                        # TODO: investigate if this is allowed
                        if self.bets[player] != max(self.bets.values()):
                            raise PokerError(
                                "Checked when checking is not allowed. You have thus folded."
                            )
                        await self._call()
                    case "raise":
                        if msg.amount is None:
                            raise PokerError(
                                "Amount was not specified with raise. You have thus folded"
                            )
                        await self._raise(msg.amount)
                    case "fold":
                        self._fold()
                    case "all in":
                        await self._allIn()
            except (PokerError, ValidationError) as e:
                if isinstance(e, PokerError):
                    self._fold()
                    self.renewStateEvent.set()
                await self._sendQueue.put({"type": "error", "errormessage": str(e)})
                continue
                # TODO: how do I get rid of this player?
                # choice = "fold"
                # self._fold()

                continue
            # not the case only if the player has folded
            if self.playerCycle and self.playerCycle[0] == player:
                self.playerCycle.rotate(-1)  # not needed after a fold
            # advance turn
            await self._sendQueue.put(
                {
                    "type": "info",
                    "msg": f"{msg.choice} OK",
                }
            )
            # Only here the turn is *over*
            self.renewStateEvent.set()
            self.turnNr += 1
            # if choice != "fold":
            # self.playerCycle.rotate(-1)

    def _shuffle(self):
        self.genericState = []  # generic state is community cards

        self.allInPlayers = set()

        # advance the dealer by one
        self.playerCycle.rotate(-self.playerCycle.index(self.currentDealer) - 1)
        self.currentDealer = self.playerCycle[0]

        # set all bets back to zero and shuffle the deck
        self.bets = {k: 0 for k in self.bets}
        cardsLeft = self.cards.copy()
        # clear the deck again
        self.deck = LifoQueue()
        for _ in self.cards:
            card = random.choice(cardsLeft)
            cardsLeft.remove(card)
            self.deck.put(card)

        # dish out cards
        for player in self.playerCycle:
            self.hands[player] = (self.deck.get(), self.deck.get())

    def _bust(self, player: UUID):
        if player == self.currentDealer:
            seats = list(self.bank)
            self.currentDealer = seats[seats.index(player) - 1]
        # self.UUIDs.remove(player)
        self.popPlayer(player)

    async def _blinds(self):
        if len(self.bank) < 2:
            # so someone has won, only one player left. End the game
            self.stop()
            return

        # first determine the large and small blinds
        self.playerCycle.rotate(-self.playerCycle.index(self.currentDealer))
        if len(self.playerCycle) > 2:
            self.playerCycle.rotate(-1)
        smallBlind, bigBlind = self.playerCycle[0], self.playerCycle[1]

        self._bigBlindID = bigBlind
        self._smallBlindID = smallBlind

        if self._smallBlind > self.bank[smallBlind]:
            self.notices.append(f"{self.playerNames[smallBlind]} has gone bust.")
            self._bust(smallBlind)
            await self._blinds()
            return

        if self._bigBlind > self.bank[bigBlind]:
            self.notices.append(f"{self.playerNames[bigBlind]} has gone bust.")
            self._bust(bigBlind)
            await self._blinds()
            return

        self.bank[smallBlind] -= self._smallBlind
        self.bets[smallBlind] += self._smallBlind

        self.bank[bigBlind] -= self._bigBlind
        self.bets[bigBlind] += self._bigBlind

    async def _call(self):
        currentPlayer = self.playerCycle[0]
        currentBet = self.bets[currentPlayer]
        # call means: to the same amount as current max bet
        previousBet = max(self.bets.values())
        additionalBet = previousBet - currentBet
        if additionalBet == 0:
            # we check ...?
            pass

        # increase bet and decrease bank. Only legal if bank contains enough. Otherwise, fold.
        if self.bank[currentPlayer] < additionalBet:
            # just go all in then
            await self._allIn()
            return
            # raise PokerError("Insufficient funds to call. You have thus folded.")
        # now we know it is legal, do it
        self.bank[currentPlayer] -= additionalBet  # subtract from bank
        self.bets[currentPlayer] += additionalBet  # put in the new bet
        self.actionsOwed.remove(currentPlayer)

    async def _raise(self, amount: int):
        if amount < 10:
            raise PokerError(
                "Amount provided is lower than minimum bet. You have thus folded."
            )
        # to raise, we need to make sure the new amount is higher
        currentPlayer = self.playerCycle[0]
        currentBet = self.bets[currentPlayer]
        previousBet = max(self.bets.values())

        # if the new bet is not higher than prev, fold
        if (currentBet + amount) < previousBet:
            raise PokerError(
                "You have raised to an amount lower than required. You have thus folded."
            )

        # if insufficient funds, fold too
        if amount > self.bank[currentPlayer]:
            raise PokerError(
                "The raise is lower than required. You have thus folded."
            )

        # sufficient funds and the amount to get to is legal, so we can safely raise
        self.bank[currentPlayer] -= amount  # subtract from bank
        self.bets[currentPlayer] += amount  # put in the new bet
        self.actionsOwed = set(self.playerCycle)
        self.actionsOwed.remove(currentPlayer)

    def _fold(self):
        # fold means that we remove them from the playercycle.
        currentPlayer = self.playerCycle.popleft()
        self.actionsOwed.remove(currentPlayer)
        # also get rid of the hand
        self.hands[currentPlayer] = None

    async def _allIn(self):
        # shortcut for just raising with all you have
        player = self.playerCycle[0]
        bankAmount = self.bank[player]

        # if insufficient funds, fold too
        if bankAmount > self.bank[player]:
            raise PokerError(
                "The raise is lower than required. You have thus folded."
            )

        # sufficient funds and the amount to get to is legal, so we can safely raise
        self.bank[player] = 0  # subtract from bank
        self.bets[player] += bankAmount  # put in the new bet

        self.playerCycle.popleft()
        self.allInPlayers.add(player)

    def _findWinner(self) -> list[tuple[int, str, UUID]]:
        scores: list[tuple[int, str, UUID]] = []
        for player in self.hands:
            hand = self.hands[player]
            if hand is None:
                continue
            scores.append((*_rankHand(hand, self.genericState), player))
        return scores

    def _awardWinnigs(self, hands: list[tuple[int, str, UUID]]) -> dict[UUID, int]:
        winnings: dict[UUID, int] = {}
        bets = self.bets.copy()
        for nthBestHand in hands:
            playerID = nthBestHand[2]
            playerBet = bets[playerID]
            # if he went all in, he does not get everything, only up to his bet from all players
            payout = 0
            for bet in tuple(bets.items()):
                awardOfBet = min(
                    playerBet, bet[1]
                )  # how much is owed to the player from a bet
                bets[bet[0]] -= awardOfBet  # deduct from their bet
                payout += awardOfBet  # add to payout
            winnings[nthBestHand[2]] = payout

        if sum(bets.values()) > 0:
            raise PokerError(
                "Bets remained in the pot, though all players have had their payout."
            )
        return winnings

    def _bettingOpen(self) -> bool:
        if len(self.playerCycle) > 1:
            return True
        if not self.playerCycle or not self.allInPlayers:
            return False
        return self.bets[self.playerCycle[0]] < max(self.bets.values())


# compile time verification
_check: Game = Poker()
