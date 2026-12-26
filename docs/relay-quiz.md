# Relay Quiz Challenge

Public lobby: `/relay-quiz/`. Super Admin setup: `/relay-quiz/manage/`.

Personal invitations are saved in the visitor's session for seven days, so signing in and opening the lobby or plain challenge page does not lose referral attribution. The first valid invitation is retained per challenge until accepted by POST. Existing players with no inviter or sharing credit can accept their first invitation, even after completing every question. Once assigned, the inviter cannot change. Self-invites are excluded. Use Copy link or WhatsApp, since ordinary challenge URLs have no inviter token.

Relay settings include an optional cover image, shop name, owner name, shop details and start/end dates. The image uses the same JPEG/PNG/WebP validation and 5 MB/16 MP limits as question images. Public challenge cards, invitation pages and the play screen show the details. Dates use India time and are inclusive; blank dates keep existing relays unrestricted. Upcoming and ended relays reject Start, Next and Answer POSTs without changing earned points. Pausing still overrides the dates. Migration 0003 only adds optional fields and leaves existing progress and awards intact.

Create a draft, add at least two active questions (four distinct options and one correct answer each), then publish. Default answer points are 10 and sharing bonus points are 5. Answer points can be 1-1000; sharing points can be 0-1000. Rates are recorded when each participant starts; changes apply to new participants. Pause a challenge to stop new play while retaining points.

The participant presses Start to receive a server-assigned question. A wrong answer earns zero points and changes the question. Unseen and unsolved questions are prioritised; previously solved questions can reappear during retries but never earn points twice. Once all active questions are solved, the player can share or return when questions are added. Question text, images, image descriptions and answers are immutable after assignment; Super Admin can disable a question and add a replacement.

After the player's first correct answer, Copy link and WhatsApp expose their invitation URL. New friends press Start; existing players press Accept challenge & play again. The next correct answer after acceptance awards one sharing bonus to the inviter. Answer points remain once per question: replaying an already-solved question awards zero answer points. Fully completed players receive a replay question while a sharing bonus is pending. A wrong answer gives another question. One sharing credit per recipient per relay remains enforced in the database. Invitation visits and repeated acceptance or submissions award nothing.

The six new tables store challenges, questions, player runs, answer attempts, answer credits and sharing credits. Unique constraints and challenge/run row locks enforce scoring and attribution. Correct-answer values are never placed in participant form fields. Answers are authenticated POST/CSRF operations and rate limited. Public invitations show a player alias instead of phone numbers. Challenge creation and answer-bank management require active Super Admin access.

Homepage and My points display Treasure Hunt and Relay Quiz totals separately; the existing rewards wallet is not modified. The Relay game scores are not cash. The existing Quiz and Puzzles cards retain their Coming soon dialogs.

Deployment: install the registered `relay_quiz` app migration, collect static assets and restart only the Mypincod services. Migration 0001 adds the six tables and preserves existing users, quizzes and Treasure Hunt progress. Do not reverse it after live participants join. No example challenges or questions are added to production automatically.

Validation includes 27 relay tests plus 146 existing quiz/hunt/onboarding/SEO/pincode tests; a real migration rehearsal; and a three-player browser relay with admin-authored questions, wrong-answer retry, correct awards, invitation signup return, copied link, WhatsApp link, replay deduplication, separate game points and 320-1440px layouts.

Question images are optional JPEG, PNG or WebP uploads, limited to 5 MB and 16 megapixels. Uploads are decoded, normalized and stripped of metadata; administrators can preview them and provide an accessible description. Migration 0002 adds the image and description fields without changing existing questions or credits.

The lobby, challenge page and play screen explain participation and scoring. Each accepted answer opens a one-time result dialog titled ?Challenge your friends?. Personal Copy link and WhatsApp controls unlock after the first correct answer. Refreshing does not reopen the result; eligible players can reopen sharing manually. Wrong answers keep their retry flow and never deduct points.

Your link activity counts distinct directly invited members who accepted, submitted an answer after accepting (right or wrong), and confirmed a sharing credit. Old answers do not count as a replay. The lobby deduplicates members across challenges. Migration 0004 adds an optional invitation-acceptance timestamp; old invitations without it retain their existing activity counts. Existing credits and saved point rates are unchanged. This rule applies to new acceptances; it does not automatically award past untracked visits.
