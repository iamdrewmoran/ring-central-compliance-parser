# RingCentral Compliance Export Parser

A Python script for Information Security and Legal teams to parse [RingCentral Team Messaging compliance exports](https://developers.ringcentral.com/guide/team-messaging), filter data by investigation subject, and generate formatted PDF reports.

Built to replace a fully manual review process — instead of sifting through raw JSON export files, this script cross-references all export data, filters it down to the relevant subject(s), and produces a clean, confidential PDF report ready for Legal review.

---

## Features

- **Subject-based filtering** — finds all chats a user is a member of and pulls all associated messages, tasks, notes, events, and files
- **Correspondence mode** — filter to conversations between two specific people using `--with`
- **Direct message isolation** — use `--direct-only` to limit to 1-on-1 chats
- **Chat scoping** — narrow any report to a specific chat ID using `--chat-id`
- **Multi-export support** — process multiple zip files at once as separate reports or merge them into one unified report with automatic deduplication
- **PDF report generation** — dual-view report with conversations grouped by chat and a flat chronological view; subject/correspondent messages are color-highlighted
- **File catalog** — all referenced attachments are catalogued with metadata (name, size, creator, associated chat)

---

## Requirements

- Python 3.10+
- [reportlab](https://pypi.org/project/reportlab/)

Install the dependency:

```bash
pip install reportlab
```

---

## Usage

```
python rc_compliance_parser.py <export_zip(s)> -s <subject_user_id> [options]
```

### Arguments

| Argument | Short | Description |
|---|---|---|
| `zip_paths` | | One or more paths to RingCentral compliance export `.zip` files |
| `--subject` | `-s` | **(Required)** RingCentral user ID of the investigation subject |
| `--output` | `-o` | Output directory for generated reports (default: `./compliance_output`) |
| `--with` | `-w` | Second user ID — filter to conversations between subject and this person |
| `--direct-only` | | Limit `--with` results to Direct (1-on-1) chats only |
| `--chat-id` | `-c` | Narrow the report to a specific chat/conversation ID |
| `--merge` | `-m` | Merge multiple export zips into one unified report (deduplicates overlapping records) |

---

## Examples

**Basic — single export, all activity for a subject:**
```bash
python rc_compliance_parser.py export.zip -s 62288329016
```

**Narrow to a specific chat:**
```bash
python rc_compliance_parser.py export.zip -s 62288329016 --chat-id chat_abc123
```

**Correspondence between two people (all shared chats):**
```bash
python rc_compliance_parser.py export.zip -s 62288329016 --with 73399440027
```

**Correspondence between two people (Direct messages only):**
```bash
python rc_compliance_parser.py export.zip -s 62288329016 --with 73399440027 --direct-only
```

**Multiple exports — one report per zip:**
```bash
python rc_compliance_parser.py export_week1.zip export_week2.zip export_week3.zip -s 62288329016
```

**Multiple exports — single merged report:**
```bash
python rc_compliance_parser.py export_week1.zip export_week2.zip export_week3.zip -s 62288329016 --merge
```

**All options combined:**
```bash
python rc_compliance_parser.py export_week1.zip export_week2.zip \
  -s 62288329016 \
  --with 73399440027 \
  --direct-only \
  --merge \
  -o ./legal_reports
```

---

## How It Works

RingCentral compliance exports are zip files containing separate JSON files for each data type: `chats`, `members`, `guests`, `posts`, `tasks`, `notes`, `events`, and `files`. Records across these files are linked by ID.

The script:

1. Extracts and loads all JSON data from the zip file(s)
2. Builds lookup indexes for members, guests, and chats
3. Resolves user IDs to display names throughout
4. Applies filters (subject membership, correspondent, chat type, specific chat ID)
5. In group chats under `--with` mode, keeps only messages sent by either person
6. In merge mode, deduplicates overlapping records across exports by ID (retaining the most recently modified version)
7. Generates a PDF report with four sections:
   - **Cover page** — subject details, export period, and summary statistics
   - **Section 1** — conversations grouped by chat with participant lists
   - **Section 2** — all messages in flat chronological order with date separators
   - **Section 3** — tasks, notes, and events
   - **Section 4** — file/attachment catalog table

Subject messages are highlighted in **yellow**. Correspondent messages (when using `--with`) are highlighted in **blue**. Deleted messages are flagged in red.

---

## Output

Reports are saved to the output directory (default: `./compliance_output`) and named automatically:

```
# Standard mode
compliance_report_<Name>_<UserID>_<source>_<timestamp>.pdf

# Correspondence mode
compliance_report_<SubjectName>_with_<CorrespondentName>_<source>_<timestamp>.pdf
```

---

## Notes

- If a subject ID is not found in the export, the script warns you and lists all available member IDs so you can identify the correct one
- If `--chat-id` references a chat the subject is not a member of, the script proceeds with a warning rather than exiting
- `--direct-only` requires `--with` and will error if used alone
- RingCentral exports are typically limited to 7-day windows; use multiple zips with `--merge` for longer investigation periods

---

## Disclaimer

This tool is intended for use by authorized personnel conducting lawful compliance reviews. Ensure your use complies with your organization's policies, applicable privacy laws, and any relevant legal holds or data governance requirements.
