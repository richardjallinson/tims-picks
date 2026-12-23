# Tims picks

Claude's daily picks for the Tim Hortons NHL Hockey Challenge, read by the Puck Picker app. Jerry (ChatGPT) picks separately, below.

A scheduled job asks Claude once a day at about 12:00 PM Toronto time and saves the answer in
`picks.json`. Claude gets each player's NHL numbers and the opposing goalies' save percentages,
and searches the news for injuries and who starts in goal. It needs the repository secret `ANTHROPIC_API_KEY`. To run it by hand, open
Actions, choose "Claude's daily picks" and press Run workflow. It does nothing if today's picks
are already out.

## Jerry (ChatGPT)

Jerry makes her own three picks and never sees Claude's. No AI is called from here for this, so it costs nothing.

| File | Who writes it | What it is |
| --- | --- | --- |
| `jerry/groups.json` | the "Jerry's picks" job, each morning | today's groups and stats, with nobody's picks in it |
| `jerry/picks.csv` | Jerry | `date,group,player,team,reason`, three new rows a day |
| `jerry/accepted.json` | the job, as soon as Jerry saves | the picks that passed the checks, and what was wrong with the rest |

A pick counts when it is for today, the player is in that group, and his game hasn't started. A later row for
the same group replaces the earlier one until that player's game starts. The app reads only `accepted.json`.

## Look back

`lookback.py` saves each day's three groups before the games and who scored after them, in `history/days.json`.
The app's Look back page reads that file. No AI is called, so it's free.

Not affiliated with Tim Hortons or the NHL.
