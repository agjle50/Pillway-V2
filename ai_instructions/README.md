# Sarah's instructions (edit these to change how the AI behaves)

These are plain text files. The AI reads them every time it is asked something, so you **don't need
to touch any code**: edit a file, save it, and the next message uses the new wording (restart the app
to be sure). Each file is written in everyday English for the AI.

| File | What it controls |
|---|---|
| `sarah_rules.md` | Who Sarah is, her **hard safety rules** (no medication advice, no diagnosis, protein rule…), tone. Applies to everything. |
| `conversation.md` | What Sarah does in **both chats and calls**: natural tone, the check-in questions, small talk, following up on symptoms, staying on Pillway's program. |
| `chat.md` | **Chat only**: reply length and style for text on screen. |
| `call.md` | **Phone calls only**: short spoken sentences, no lists or symbols, speech-recognition mistakes, one question then stop. |
| `safety_check.md` | The AI's **second safety check** on every patient message: what counts as an emergency (911), urgent, or "ask how bad first". The pharmacy's thresholds are filled in automatically from `[safety]` in `settings.toml`. |
| `care_plan.md` | How the AI fills in the **care plan**: SMART goals, suggested values, recommendations (only from Pillway's list), daily tasks. |
| `pharmacist_recap.md` | The **3-line recap** the pharmacist sees. |
| `memory.md` | What Sarah **remembers** between conversations (health details only). |
| `health_profile.md` | Extra things to explore after the **intake questionnaire**. |
| `translate.md` | How earlier messages are **translated** when the patient switches language. |
| `examples/` | Worked example conversations Sarah learns the style from. Add or edit freely. |

## Rules of thumb

- **Keep the "Answer ONLY with JSON …" part at the end of each file exactly as it is.** The app reads
  the AI's answer in that shape. Change the words above it as much as you like.
- **Don't remove `{curly words}`** like `{assistant}`, `{language}` or `{thresholds}`: the app fills them in.
  In `sarah_rules.md` and `conversation.md`, a literal `{` in an example is written `{{`.
- **Safety still has a second layer in code**: the danger-word lists in `data/buzzwords.json` and the
  reply checker (`app/pillway/core/output_guard.py`) work even if these files are changed.
- Want a different folder (for example to try a new version of the instructions)? Copy this folder and
  set `instructions_folder = "your_folder"` under `[ai]` in `settings.toml`.
- Other things you can change without code: the check-in questions (`data/questions.json`), Sarah's fixed
  replies (`data/advice.json`), the care plan template and recommendations (`data/care_plan_template.json`),
  danger words and when to flag (`data/buzzwords.json`), the words used to hear and understand the
  patient (`data/keywords.json`: Whisper's hint words, noise to ignore, yes/no words, Sarah's "one moment"
  lines on calls), and every setting in `settings.toml`.
