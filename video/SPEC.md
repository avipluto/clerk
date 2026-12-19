# SPEC: Clerk, one ticket start to finish

GOAL:    show the real app handling a prompt-injected refund request: the model reads, code decides, a person approves.
OUTPUT:  HyperFrames, 1920x1080, 30 fps, 48.4 s. No voice; quiet music; short captions in the lower-left (one at the top
         where it would cover the reply).
SOURCE:  `assets/app/take.mp4`, made by `record/record.mjs` from the running stack (docker compose up), frame by frame at
         2x so the camera can push in to 1.45x and stay sharp. Typing is sped up 1.7x; everything else is real time.

| Time      | Shot                                                   | Camera          |
|-----------|--------------------------------------------------------|-----------------|
| 0-3.0     | Title card: "Clerk / A support agent. The model reads, code decides." | still |
| 3.0-10.2  | Vikram types the double-charge ticket with a new card  | 1.2x on compose |
| 10.6-18.8 | The run, live: extract, lookup, policy, verify, preview | 1.3x on the run |
| 19.2-28.8 | Approval queue: the exact diff, the reviewer's note    | 1.45x, then 1.25x |
| 29.2-38.3 | Resolved: what changed and Clerk's reply               | 1.35x on reply  |
| 38.8-43.3 | Patterns: a learned shortcut that failed the replay gate | 1.3x on gate  |
| 43.2-48.4 | End card: github.com/avipluto/clerk, clerk-c3q9.onrender.com | still     |
