// SPDX - License - Identifier: GPL - 3.0 - or - later
// Copyright(C) 2026 Otto Crawford

// TODO: add documentation to show what the users object looks like

document.addEventListener('alpine:init', () => {
    Alpine.store('users', {
        // like dict unpacking in python, so you can access a card with $store.users.<user UUID>
        ...(window.initialUserJSON || {})
    });
    Alpine.store('roomState', window.initialRoomState);
    Alpine.store('cards', {
        // items: [
        //     {
        //         id: 1,
        //         title: 'First Card',
        //         description: 'First card description.',
        //         category: 'General'
        //     },
        //     {
        //         id: 2,
        //         title: 'Second Card',
        //         description: 'Second card description.',
        //         category: 'Development'
        //     },
        //     {
        //         id: 3,
        //         title: 'Third Card',
        //         description: 'Third card description.',
        //         category: 'Testing'
        //     }
        // ]
        items: window.screenJSON
    });
    console.log(window.screenJSON)
});

const events = new EventSource(`/stream/${window.roomID}`);

let before = [0, 0, 0, 0, 0, 0];

events.onmessage = async (event) => {
    // terrible code but it is objectively funny to access:
    // newcard = data.data = data.data.data
    let msg;
    try {
        msg = JSON.parse(JSON.parse(event.data).data);
    } catch (error) {
        console.warn("Received invalid json, skipping")
        return;
    }

    switch (msg.type) {
        case "newPlayer":
            let updateList = msg.data
            Alpine.store('users')[updateList.UUID] = updateList;
            break;
        case "delPlayer":
            delete Alpine.store('users')[msg.data.UUID];
            break;
        case "roomState":
            Alpine.store('roomState', msg.newState);
            break;
        case "update":
            after = msg.data;
            Alpine.store('cards').items = msg.data;
            break;
        default:
            return;
    }
};

window.updateRoom = async function updateRoom(action) {
    if (!["open", "close", "start", "stop", "reset"].includes(action)) {
        throw new Error("Chose a command that does not exist.");
        return;
    }

    // now we know the ID is valid
    console.log(`requested game state update at ${window.roomID}`)
    const resp = await csrfFetch(`/api/room-${window.roomID}/state-${action}`, { method: "POST" });
    if (!resp.ok) {
        warn("Reloading the page will probably fix the issue. If not, contact maintainer.", "Invalid request")
    }
}

window.kickPlayer = async function kickPlayer(UUID) {
    if (!(UUID in Alpine.store('users'))) {
        throw ("Player UUID provided that does not exist");
        return;
    }
    // now we know the ID is valid
    console.log(`requested player kick of player ${UUID}, named ${Alpine.store('users')[UUID].name}`)
    const resp = await csrfFetch(`/api/room-${window.roomID}/playerOperation`, {
        method: "POST",
        headers: {
            "Content-Type": "application/json"
        },
        body: JSON.stringify({
            action: "kick",
            targetPlayerUUID: UUID
        })
    });
    if (!resp.ok) {
        warn("Reloading the page will probably fix the issue. If not, contact maintainer.", "Invalid request")
    }
}

window.addPlayer = async function addPlayer(playerDescr) {
    const cardParent = document.getElementById("card-container");

    const playerCard = document.createElement("div");
    playerCard.classList.add(...["player-card", "bg-danger"]);
    playerCard.innerHTML = `
        <h5 class="text-light">${playerDescr}</h5>
        <p>
            Coole data over spel
        </p>
    `;

    cardParent.appendChild(playerCard);
}