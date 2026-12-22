# Test stories

Every way sound can move between your devices today, and how to check each one.
**Host** = the computer running Wavelength. **Listener** = any browser that opens the host's address.

| # | Story | Path | Status |
|---|---|---|---|
| 1 | Play iPhone music on the Mac | iPhone → AirPlay → Mac | Works (built into macOS) |
| 2 | Play iPhone music on every device at once | iPhone → AirPlay → Mac host → Lenovo, projector, other phones | New, test it |
| 3 | Play Mac music (Spotify, YouTube in a browser) on other devices | Mac host → iPhone, Lenovo, projector | New, test it |
| 4 | Play Lenovo music on other devices | Lenovo host → Mac, iPhone, projector | Works |
| 5 | Mac host stays quiet, others play (no echo) | Mac host with "Silence this laptop's speakers" on | New, test it |
| 6 | Lenovo host stays quiet, others play | Lenovo host, an app channel, silence on | Works (an "Everything" channel goes silent too) |
| 7 | Guests knock, host lets them in | Any listener while the door is set to "Guests knock" | Works |
| 8 | Host hears that a guest is in the room | Guest phone plays its knock; host has "Listen for knocks" on | New, test it |
| 9 | Two devices as a stereo pair | Exactly 2 listeners on one channel, Speaker set to Auto | Works |
| 10 | Wi-Fi drops or the host restarts | Listener reconnects on its own | Works |
| 11 | Projector or TV browser as a speaker | Open the host address in its browser | Works |
| 12 | Android phone music on other devices | Android → ? | Not yet: needs an Android app |
| 13 | iPhone straight to the Lenovo | iPhone → ? → Lenovo | Not directly: use story 2 (Windows isn't an AirPlay receiver) |
| 14 | Only one Mac app's sound (for example just Spotify) | Mac per-app channel | Not yet: Windows only today |
| 15 | Projector's own apps to other devices | Projector → ? | Not possible: the projector can't capture its own sound |
| 16 | Sync the room by ear | Two or more listeners playing; host clicks **Sync the room** on its control page | New, test it |
| 17 | Pair your phone with the laptop | Control page → **Pair a device**; scan the QR code with the phone | New, test it |
| 18 | Send phone photos and videos to the laptop | Paired phone → **Photos & files** → **Send photos & videos** | New, test it |
| 19 | Watch the laptop's videos and photos on the phone or TV | Paired device → **Photos & files** → tap a video | New, test it |
| 20 | A guest can't see your files | Unpaired device opens `/files` | New, test it: it should ask to pair |
| 21 | Phone keeps playing with the screen locked | iPhone listening, press the side button, wait 5 minutes, unlock | New, test it: the page then says whether the music ever stopped |
| 22 | Host turns one phone down or mutes it | Control page → **Speakers** | New, test it |
| 23 | Guest invites a friend and sees "Host your own" | Listening page → **Invite someone in the room**, **Host your own →** | New, test it |
| 24 | Host the party from an Android phone | Android app → **Start the party**; guests scan the QR code | New, test it |
| 25 | Back up a phone to the home drive and free up space | Home drive page → **Back up photos & videos** | New, test it |
| 26 | Guests ask for songs and vote; the host plays the most wanted | Listening page → **Song requests**; control page → **Song requests** | New, test it |
| 27 | Everyone in the party chats and reacts; the host can remove messages or clear the chat | Listening page → **Party chat**; control page → **Party chat** | New, test it |
| 28 | A laptop joins by typing the 6-digit code from the host's screen | Laptop browser → host address → **Join code** | New, test it |
| 29 | Everyone watches a movie together, in step: the host picks a video from the home drive and plays, pauses and seeks for all | Control page → **Watch together**; listening page → **Watch**; a projector or TV opens `/watch` | New, test it: use an .mp4, which plays on every phone |
| 30 | The host makes a trusted guest co-host; they let people in and run the movie from their phone | Control page → guest → **Make co-host**; their page shows **You're a co-host** | New, test it |
| 31 | Video tiles on the home drive show a frame from the video | Home drive page → **Videos** | New, test it: made on a Mac for .mp4 and .mov, otherwise by the first browser that shows it |
| 32 | Find anything on the drive: names, and words inside text, Word, Excel and PowerPoint files | Home drive page → **Find anything** | New, test it |
| 33 | Share a file with the party to view, without copying it to their phones | Home drive page → open a file → **Share with the party**; guests see **Shared with you** | New, test it |
| 34 | The host picks what to do from a list instead of hunting for buttons | Control page → **What do you want to do?** or ⌘K / Ctrl K | New, test it |
| 35 | Everyone watches a YouTube video together, in step | Control page → **Watch together** → **YouTube** → paste a link | New, test it: each screen needs the internet too |
| 36 | Everyone watches Netflix (or Prime Video, Hotstar…) together: one countdown to press play, one clock, a pause alert | Control page → **Watch together** → **Netflix & other apps** | New, test it: each person plays it in their own app, on their own account |
| 37 | My paired phone is the laptop's touchpad, keyboard (with voice typing) and media remote, e.g. for the projector | Control page → **Setup** → **Phone remote** → on, then scan the code | New, test it: a Mac first asks you to allow it in Privacy & Security → Accessibility |
| 38 | The host sees what's on and who's here at the top of the control page | Control page header | Works (automated) |
| 39 | Guests see who else is in the party | Listening page → the faces row under the title | Works (automated) |
| 40 | A knocking guest is only asked to hold the phone near the laptop when it's really listening | Knock while **Listen for knocks** is off, then on | Works (automated) |
| 41 | The guest page is one screen: what's playing, who's here, one volume number, Ask for a song, Chat, Watch | Listening page after being let in | Works (automated) |
| 42 | The host names the party; guests see "Join Sudhanshu’s party" | First-run setup or **Rename** under Guests join here | Works (automated) |
| 43 | The host puts the join code on the TV, and shares the invite to a group chat | Control page → **Show on the big screen**, **Share invite** | Works (automated); try the share sheet on a phone by hand |
| 44 | A new host is walked through setup: name, who can come in, the microphone, the code | First visit to the control page on a new laptop | Works (automated) |
| 45 | A guest sees "You’re in 🎸" the moment they're let in | Knock, then the host taps **Let in** | Works (automated) |
| 46 | The microphone is explained once before the browser asks | Control page → **Listen for knocks** or **Sync the room** | Works (automated); the browser's own prompt needs a real click |

## Demo day

**Already proven by the automated tests** (200 Python tests and 2 JS tests pass on the latest build, PR #20):
7, 9, 22, 25 to 34, 36, 38 to 46, plus the code paths behind 5, 8, 16, 17 to 20, 23, 35 and 37. The tests use
a test tone and a headless browser, so they can't prove the things that need real hardware.

**Needs your hands and devices before the demo** (in this order, about 25 minutes):

| Step | Stories | Devices | What to look for |
|---|---|---|---|
| 1. Start Wavelength on the Mac and open `localhost:8765/control` | 44, 42 | Mac | Setup asks four questions once; the name shows in the header |
| 2. Play Spotify or YouTube on the Mac; let the iPhone in | 3, 7, 45, 39 | Mac, iPhone | "You’re in" on the phone, sound within a few seconds |
| 3. Turn on **Silence this laptop's speakers** | 5 | Mac, iPhone | The Mac goes quiet, the phone keeps playing |
| 4. AirPlay the iPhone's music to the Mac | 1, 2 | iPhone, Mac, a second phone | The second phone plays the iPhone's song |
| 5. **Show on the big screen** on the projector, scan it with a second phone | 43, 11 | Projector, phone | Code readable from across the room; the projector can also be a speaker |
| 6. **Listen for knocks**, then knock from a phone held near the Mac | 46, 8 | Mac, phone | Explainer first, then the browser's prompt, then ✓ by the name |
| 7. **Sync the room** with two phones playing | 16 | Mac, 2 phones | "Synced"; a second run says "Already in sync" |
| 8. Ask for a song, chat and react from two phones | 26, 27 | 2 phones | Shows on the other phone and the Mac within seconds |
| 9. **Watch together**: an .mp4 from the home drive, then a YouTube link | 29, 35 | Mac, phone, projector | Same frame on every screen; pause pauses all |
| 10. Pair the iPhone, send photos, open a video from the drive | 17 to 19, 25 | iPhone | Lands in **Wavelength Shared**; the video plays within a second |
| 11. **Phone remote** for the projector | 37 | Paired iPhone, Mac | Mac asks for Accessibility first (you allow it) |
| 12. Lock the iPhone for 5 minutes while it plays | 21 | iPhone | The page says whether the music ever stopped |
| 13. Android host (only if you'll show it) | 24 | Android phone | Install the app first; it's not connected to this Mac now |

**Not shown in a Mac demo:** 4 and 6 (Lenovo/Windows host), 14 (one Mac app's sound only), 12, 13 and 15 (not possible
today; 24 covers Android).

## How to run the new ones

**Start Wavelength on the Mac** (in Terminal, from the project folder):

```bash
.venv/bin/python wavelength.py
```

The first time a listener connects, macOS asks to let Terminal record system audio. Click **Allow**. If you missed
it: System Settings → Privacy & Security → Screen & System Audio Recording → turn on Terminal under
"System Audio Recording Only", then restart Wavelength.

**Story 1 and 2: iPhone → everything**

1. On the Mac: System Settings → General → AirDrop & Handoff → turn on **AirPlay Receiver**.
2. On the iPhone: play a song, open Control Center, tap the AirPlay icon on the music card, pick the MacBook.
   The song plays on the Mac (story 1).
3. On the Lenovo, the projector or another phone: open `http://fcs-macbook-pro.local:8765`
   (or `http://192.168.1.5:8765`), knock, and let them in on the Mac's control page
   (`http://localhost:8765/control`). Tap play. Every device plays the iPhone's song (story 2).

**Story 3:** play anything on the Mac instead of AirPlay. Listeners hear it.

**Story 5:** on the control page turn on **Silence this laptop's speakers**. The Mac goes quiet; listeners keep
playing. Turn it off and the Mac plays again.

**Story 8:** on the control page turn on **Listen for knocks** and allow the microphone. Knock from a phone with
its volume up, held near the Mac. Its card gets **✓ In the room**.

**Story 16:** get two or more devices playing (for example the iPhone and the Lenovo), standing within a few
metres of the Mac with their volume up. On the control page click **Sync the room** and allow the microphone. Each
device ticks a few times in turn; after about 2 seconds per device the page shows how far apart they were and who
was moved. Click it again: it should say **Already in sync**.

**Stories 17 to 20:** on the Mac's control page, under **Your devices**, tap **Pair a device**. Scan the QR code
with the iPhone camera, keep the name, tap **Pair**. Tap **Send photos & videos**, pick a few from Photo Library; they
land in **Wavelength Shared → From My iPhone** in your home folder (**Open shared folder** opens it). Put a video in
that folder on the Mac and tap it on the phone: it should start playing within a second and let you skip around. On
a device you didn't pair, open `http://192.168.1.5:8765/files`: it should ask for a code and show nothing.

**Stories 21 to 23:** on the iPhone, open the listening page and tap play (**Keep playing when the screen locks**
is on by default on phones). Lock the phone and leave it for 5 minutes: the music should keep going, and the lock
screen should show a player with the channel and the Mac's name. Note the time of any gap. Then on the Mac's
control page, under **Speakers**, drag that phone's slider to 40% and tap **Mute**: the phone should follow within
a second and say who changed it. On the phone, tap **Invite someone in the room**: the share sheet should open with
the room's link.

**Story 24:** build and install the app (android/README.md), open **Wavelength** on the Android phone and tap
**Start the party**. Allow the audio permission and **Start now**. Play a song in YouTube Music or Spotify on that
phone. On the iPhone or the Mac, scan the QR code at the top of the host panel: the song should play there in sync.
Note any app that comes through silent.

**Story 25:** on a paired phone, open the home drive (the listening page's **Home drive** link) and tap **Back up
photos & videos**. Pick 20 or so, including a video. Each should land in "From <phone>/<month it was taken>" on
the host, and the page should say how much space you can free. Then pick the same ones plus a few new ones: only
the new ones should upload. Lock the phone halfway through a big video and check that picking again resumes.

**Story 26:** with two phones in the party, type a song on one under **Song requests** and tap **Ask**. Within 4
seconds it should show on the other phone and on the Mac's control page. Tap ▲ on it from the second phone: its
count goes to 2 and it moves to the top. Ask for the same song again with different capitals: it should count as a
vote, not a second entry. On the Mac, tap **Find** (it opens a YouTube search), start the song, then tap **Play
now**: both phones should show **Now playing** with who asked for it.

**Story 27:** with two phones in the party, type a message under **Party chat** on one and tap **Send**. Within 2
seconds it should show on the other phone and on the Mac's control page, with the sender's name and emoji. On the
second phone tap **☺ +**, then 🔥: the count shows on both phones and on the Mac. A phone that hasn't been let in
should not see the chat at all. On the Mac, tap **Remove** on one message, then **Clear**: both phones empty out.
Stop and restart Wavelength: the chat is gone.

**Story 28:** with the door on **Guests knock**, the Mac's control page shows **On a laptop?** with an address and a
6-digit code. On another laptop on the same Wi-Fi, open that address, type a name and the code, and press **Join**:
it should start playing at once, with no knocking, and show under **In the party** on the Mac as "came in with the
code". A wrong code should say it doesn't match; after 5 wrong tries that laptop has to knock instead. **New code**
on the Mac replaces the code at once, and it changes on its own every 5 minutes.

## What to note for each

- Did sound play on every listener? Note any that didn't, and its status badge.
- Echo between devices? Click **Sync the room** first; if one still sounds late, try **Sync adjust** on that one.
- Delay from pressing play or pause on the iPhone to the listeners (about 2 s through AirPlay is normal).
