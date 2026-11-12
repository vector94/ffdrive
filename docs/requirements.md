# Data Storage Optimization: requirements

*Last updated: 11 November 2026*

## About this document

This document describes what our tool for Ericsson's Data Storage Optimization challenge has to do. The tool's working name is Slimstore. It has four parts: who the tool is for (stakeholders), what they do with it (use cases), what the tool must do (functional requirements), and how well it must do it (non-functional requirements). After them come a first picture of the design, the proposed tools, how a recording is processed, and how search will work.

We are designing a general tool that any organisation could use, with Ericsson as the first example. In short, the tool frees up storage without losing information, and makes the content searchable and usable by AI.

Please review each section and comment where you disagree or something is missing.

### The example used in this document

Every example in this document uses the same made-up situation. A team's shared site has reached its storage limit, and the storage admin has to free space. Five files are involved.

| File | What it is | Where it is | Size |
|--------------------|------------------------------------------|--------------------|------------------|
| Kickoff.mp4 | A 2-hour recording of a kickoff meeting. | Team site | 1,000 MB (1 GB) |
| Roadmap.pdf | The presentation shown in that meeting, with 40 slides. | Team site | 12 MB |
| Roadmap (1).pdf | The same file, downloaded by a colleague and uploaded again. | A personal drive | 12 MB |
| Roadmap-v2.pdf | A later version of the roadmap, with three slides changed. | Team site | 12 MB |
| Sales-deck.pdf | A different presentation that reuses six of the roadmap slides. | Team site | 8 MB |

Together they take 1,044 MB. In the examples, the recording gets a smaller version of about 2 MB and the copy is deleted. That leaves 34 MB, a saving of 97%.

The files, people and numbers are made up to show what each requirement means. Only the recording's sizes come from Ericsson. Their description of the challenge, which we call the brief, says a 2-hour, 1 GB recording becomes about 2 MB of text and slide images.

### Words we use

| Word | What we mean | Example |
|----------------|--------------------------------------------|----------------------------------------|
| Brief | Ericsson's written description of the challenge. | It asks for a tool that frees up storage "without losing information". |
| Place | Somewhere files are stored. | A team's shared site, a personal drive, a folder. |
| Scan | Look through a place and list the files in it with their details. | The scan finds five files, 1,044 MB in total. |
| Process | Open a file and break it into its parts, so the tool knows what is inside. | Roadmap.pdf becomes 40 slides with their text. |
| Duplicate | A file whose content is exactly the same as another file's. | Roadmap (1).pdf is a duplicate of Roadmap.pdf. |
| Repeated part | The same slide or page inside two different files. | The six slides that Roadmap.pdf and Sales-deck.pdf share. |
| Related | Connected in some way: a copy, a version, sharing parts, or a document shown in a recording. | Roadmap.pdf was shown in Kickoff.mp4. |
| Shrink | Make a smaller version of a file. The original is kept until clean-up. | Making the 2 MB version of Kickoff.mp4. |
| Smaller version | A file's information in a much smaller form. | For Kickoff.mp4: the text of what was said and one image per slide, about 2 MB in place of 1 GB. |
| Clean up | Remove what is no longer needed, after the admin has reviewed and approved it. | Deleting Roadmap (1).pdf, and Kickoff.mp4 once its smaller version exists. |
| Content owner | The person responsible for a document or recording. | The presenter who made Roadmap.pdf. |

## Stakeholders

A stakeholder is anyone who uses the tool, is affected by it, or decides about it. There are four.

| Stakeholder | Who they are | What they have at stake | Example |
|--------------|------------------------|------------------------------------|--------------------------|
| Storage admin | Looks after storage and has to free room. The main user. | Runs the tool whenever storage needs cleaning up, for example when a shared space is full or someone leaves. Sets the general rules, follows the organisation's storage and data rules (such as a storage limit per site, or how long files must be kept), and shows how much was saved. | The person who looks after the team site that has reached its storage limit. |
| Content owner | The person responsible for a document or recording: whoever made it or owns it, or a manager or secretary acting for them. | Decides whether their content is important and must be left alone. Wants recordings preserved faithfully, one official version of a document, and no file lost wrongly. | The presenter of the kickoff meeting, who made Roadmap.pdf and knows it is still in use. |
| General users | Any employee looking something up. | Find information in old recordings and documents. Are sometimes the people recorded. | A new employee who wants to know what was said about the launch date in the kickoff. |
| AI and data team | Data analysts and people building assistants or models. | Need the organisation's content as clean, structured data. | A team building an internal assistant that answers questions from company material. |

### What we merged, and what we split

Each stakeholder is a group of more specific roles. We list them because they lead to different requirements later.

- Storage admin includes whoever handles a leaver's files, and whoever pays for storage and sets the rules. In a large organisation these can be different people.
- Content owner includes content creators, file owners and document owners. We split it from General users after agreeing that the storage admin cannot decide which document is important. This person makes a decision the tool has to obey.
- General users includes people searching and people who appear in recordings.
- The hackathon jury is not a stakeholder of the product. They are the people we present to at the end.

The appendix has our first, detailed reading of Ericsson's brief, which this list came from.

## Use cases

A use case is one thing a stakeholder does with the tool to get something they want. There are 12, and each has a priority:

- **Core (8 use cases):** without these, the tool does not do what Ericsson asks. The brief names three main goals: save storage, make content searchable, and make it usable by AI. It also asks us to show the percentage of storage saved in our final presentation.
- **Next (4 use cases):** useful, but the tool meets those goals without them. The brief lists them among its suggested use cases, or they are a protection we added ourselves.

These apply to all content: recordings, presentations, PDFs and other files. They are in the order the storage admin would work through them. Each has an example, using the five files described in About this document.

| # | Use case | Who | In simple words | Example | Priority |
|-----|--------------|-------------|-----------------------------|-----------------------------|----------|
| 1 | Scan storage | Storage admin | Tell the tool which places to look in, such as a shared site, a personal drive or a folder. See what is there and what takes the space. | The admin picks the team site and a personal drive. The tool lists 5 files, 1,044 MB in total, and shows that one recording takes 1 GB of it. | Core |
| 2 | Find duplicate files | Storage admin | Find the same file stored in several places, whatever it is named. | Roadmap.pdf on the team site and Roadmap (1).pdf in a personal drive are found to be the same file. | Core |
| 3 | Process content | Storage admin | Choose which files the tool should open. It breaks each one into its parts: slides or pages and their text, and for recordings the spoken words and the slides shown. | Roadmap.pdf becomes 40 slides with their text. Kickoff.mp4 becomes the text of what was said and one image per slide shown. | Core |
| 4 | Find repeated parts | Storage admin | Find the same slide or page inside different files, including slightly changed versions. | Six slides of Roadmap.pdf also appear in Sales-deck.pdf. Roadmap-v2.pdf differs from Roadmap.pdf in three slides. | Next |
| 5 | See what is related and how | Storage admin, general user | Pick any document or recording and see what is connected to it and how: copies, versions, files that share parts with it, and which documents were shown in which recordings. | Picking Roadmap.pdf shows one copy, one later version, six slides shared with Sales-deck.pdf, and that it was shown in Kickoff.mp4. | Next |
| 6 | Set the rules | Storage admin, content owner | The admin sets general rules for what the tool may shrink or delete. The content owner decides whether a piece of content is important and must be left alone. | The admin sets "recordings older than one year may be shrunk". The presenter marks Roadmap.pdf as important, so the tool leaves it alone. | Next |
| 7 | Shrink content | Storage admin | Make a much smaller version of a large file that keeps its information. The original stays until clean-up. | Kickoff.mp4 (1 GB) gets a smaller version of about 2 MB: the text and the slide images. | Core |
| 8 | Clean up | Storage admin, content owner | Review what the tool proposes to remove: duplicates, originals that now have a smaller version, and empty files. Files the tool cannot open are listed for the admin to decide. Approve, delete, and undo if needed. | The tool proposes deleting Roadmap (1).pdf, a copy, and Kickoff.mp4, which now has a smaller version. The admin approves both. | Core |
| 9 | See the savings | Storage admin | Show the space used before and after, and the percentage saved. | Before: 1,044 MB. After: 34 MB. Saved: 97%. | Core |
| 10 | Search and ask | General user | Find information in one place: type a keyword or subject and get the matching passages from any recording or document, or ask a question or make a request in plain words and get an answer. Both show where it came from. | Typing "launch date" returns the passage from the kickoff where it was discussed, with the slide on screen. Asking "When is the launch?" returns an answer with that passage as its source. | Core |
| 11 | Use a smaller version | General user | Open a shrunk file and still get what the original contained. | Someone opens the smaller version of Kickoff.mp4 and reads what was said next to each slide, without the video. | Next |
| 12 | Get clean data | AI and data team | Take the content of recordings and documents in a structured form a model or analyst can use. | The AI team takes the kickoff's text as a JSON file, with the slide, time and speaker for each part. | Core |

Notes on this list:

- Left out for now: rebuilding a watchable video from the text and slides, and compressing recordings that must stay as video.
- Design idea for use case 5: the tool could keep a map of how files, slides and recordings are connected (a graph), and use it to answer "what is related to this file?".
- Not in the brief, added by us: use case 6 (Set the rules), and the undo in use case 8.

## Functional requirements

A functional requirement is one thing the tool must be able to do so that a use case works. Each is written so it can be checked with a yes or no: either the tool does it or it does not. There are 56, grouped by the 12 use cases.

The Basis column says where each requirement comes from:

- **Stated:** Ericsson's brief asks for it directly.
- **Implied:** the brief does not say it in so many words, but it follows from what the brief asks.
- **Added:** our own idea or protection. It is not in the brief. There are 18 of these, and they need the closest look, because Ericsson did not ask for them.

Each requirement has an example, using the five files described in About this document. An example shows what the requirement means. It is not part of the requirement.

### 1. Scan storage

Priority: core. Who: storage admin.

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| 1.1 | The admin can choose one or more places to scan, such as a shared site, a personal drive or a folder. | The admin selects the team site and a colleague's personal drive. | Implied |
| 1.2 | The tool lists every file it finds with its name, type, size, location, owner and dates. | "Roadmap.pdf, PDF, 12 MB, team site, owned by the presenter, last changed in January." | Implied |
| 1.3 | The tool shows the total size and how it splits by type of content. | "1,044 MB in total: recordings 1,000 MB, presentations 44 MB." | Added |
| 1.4 | The scan flags files that are empty or that the tool cannot open. | A 0 KB file is flagged as empty. A password-protected PDF is flagged as "cannot open". | Added |

### 2. Find duplicate files

Priority: core. Who: storage admin.

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| 2.1 | The tool finds files whose content is exactly the same, even when the name, location or date differs. | Roadmap (1).pdf in a personal drive is found to be the same as Roadmap.pdf on the team site. | Stated |
| 2.2 | It groups the copies and shows where each one is. | "Roadmap: 2 copies. One on the team site, one in a personal drive." | Implied |
| 2.3 | It shows how much space the extra copies take. | "The extra copy takes 12 MB." | Implied |

### 3. Process content

Priority: core. Who: storage admin. Use cases 4, 5, 7, 10, 11 and 12 work from what this one produces.

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| 3.1 | The admin can choose which files the tool opens and breaks into parts, and sees how far it has got. | The admin selects the recording and the four presentations, and sees "3 of 5 files done". | Added |
| 3.2 | The tool splits presentations and PDFs into slides or pages. Each one gets an identifier worked out from its content, like a fingerprint: the same slide gets the same identifier wherever it appears. | Roadmap.pdf is split into 40 slides. Its slide 5 gets the same identifier as the identical slide in Sales-deck.pdf. | Stated |
| 3.3 | It extracts the text of each slide or page. | The title and bullet points of each Roadmap slide are stored as text. | Implied |
| 3.4 | For a recording, it produces the spoken words as text, with the time each part was said. | "00:42:10: The launch moves to the second quarter." | Stated |
| 3.5 | It keeps one image for each slide or screen shown in a recording, with the time it appeared. | Kickoff.mp4 showed 40 slides, so 40 images are kept. "Slide 14 appeared at 00:41:30." | Stated |
| 3.6 | It links each part of the text to the slide on screen at that time. | The sentence said at 00:42:10 is linked to slide 14, so a phrase like "as you see here" still makes sense. | Stated |
| 3.7 | It can label who is speaking. | "Speaker 1: ..." and "Speaker 2: ...", or the person's name where it is known. | Stated |
| 3.8 | It reads the text shown on each slide image captured from a recording. | A slide shown in the recording says "Launch: Q2". Those words are stored as text, so a search can find them. | Implied |
| 3.9 | If a recording already has a transcript, the tool uses it and still links it to the slides. | A newer recording was made with transcription switched on. The tool uses that transcript and adds the link to each slide. | Implied |

### 4. Find repeated parts

Priority: next. Who: storage admin.

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| 4.1 | The tool finds identical slides or pages that appear in more than one file. | Six slides appear in both Roadmap.pdf and Sales-deck.pdf. | Stated |
| 4.2 | It finds slides or pages that are nearly the same, and shows what differs. | Slide 9 of Roadmap-v2.pdf matches slide 9 of Roadmap.pdf except for one date. The tool shows the changed date. | Stated |
| 4.3 | Optional: it finds slides, pages or passages that are logically related, meaning they cover the same subject even when they look different or use different words. | A slide titled "Timeline" in one presentation and a page headed "Schedule" in another both describe the same project plan. | Added |

### 5. See what is related and how

Priority: next. Who: storage admin and general users.

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| 5.1 | For any document or recording, the tool shows the related files and the kind of relation: copy, version, shares parts, or document shown in a recording. | For Roadmap.pdf: "Copy: Roadmap (1).pdf. Later version: Roadmap-v2.pdf. Shares 6 slides with Sales-deck.pdf. Shown in Kickoff.mp4." | Implied |
| 5.2 | It matches a slide shown in a recording to the same slide in a presentation file, when that file exists. | The slide on screen at 00:41:30 in Kickoff.mp4 is recognised as slide 14 of Roadmap.pdf. | Stated |
| 5.3 | It uses and shows a file's details where they exist: document number, revision, author, date. | "Roadmap.pdf: document number 1234, revision B, written by the presenter, dated January." | Stated |

### 6. Set the rules

Priority: next. Who: the storage admin for the general rules, and the content owner for what is important.

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| 6.1 | The admin can set general rules for what the tool may shrink and what it may delete, by type, age and location. The admin does not judge individual documents. | "Recordings older than one year may be shrunk." "Nothing in the Contracts folder may be deleted." | Added |
| 6.2 | The content owner can mark a document or recording as important. The tool then never changes or deletes it. | The presenter marks Roadmap.pdf as important. The tool no longer proposes anything for it. | Added |
| 6.3 | The tool never proposes anything the rules or these marks forbid. | With the two rules above, the tool does not propose shrinking a recording made last month, or deleting a file in the Contracts folder. | Added |

### 7. Shrink content

Priority: core. Who: storage admin.

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| 7.1 | For a recording, the tool builds a smaller version from the processed parts: the text, the slide images and their timings. | Kickoff.mp4 (1 GB) gets a smaller version of about 2 MB. | Stated |
| 7.2 | For presentations and documents, it produces a smaller version that keeps all the content. | A PDF with very large pictures is saved again at a fraction of its size, with the same pages and text. | Stated |
| 7.3 | Shrinking never deletes the original. Deleting happens only in clean-up. | After shrinking, Kickoff.mp4 and its smaller version both exist, until the admin approves removing the video. | Added |
| 7.4 | Each smaller version records what it was made from: the original's name, location, size and date. | "Made from Kickoff.mp4, team site, 1 GB, recorded in January." | Implied |

### 8. Clean up

Priority: core. Who: storage admin. The content owner is told beforehand.

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| 8.1 | The tool proposes what to remove or replace. For each item it gives the reason and what is kept in its place. | "Delete Roadmap (1).pdf. Reason: exact copy. Kept: Roadmap.pdf on the team site." | Implied |
| 8.2 | For duplicates, it proposes which copy to keep. | It proposes keeping the copy on the team site and removing the one in the personal drive. | Implied |
| 8.3 | Nothing is deleted until the admin approves. The admin can approve all, some or none. | The admin approves deleting the duplicate, and leaves the recording for later. | Added |
| 8.4 | For a leaver's files, it proposes deleting only files that have a copy elsewhere, and lists the ones with no copy. | Someone leaves with 40 files. 25 also exist on team sites and are proposed for deletion. The other 15 exist nowhere else, so they are listed and kept. | Stated |
| 8.5 | People whose copy was deleted can still reach the copy that was kept. | The colleague whose Roadmap (1).pdf was removed finds a link to Roadmap.pdf in its place. | Added |
| 8.6 | Deleted items can be restored for a set period. | A file deleted by mistake is brought back within, say, 30 days. | Added |
| 8.7 | The proposals include empty files, marked as empty. | "Delete notes.docx. Reason: empty file, 0 KB." | Added |
| 8.8 | Files the tool cannot open are listed separately with the reason. The tool never selects them for deletion itself; the admin decides. | "budget.pdf: cannot open, password-protected." The admin decides whether to keep it. | Added |
| 8.9 | Optional: where an identical slide or page appears in several files, the tool can keep it once and remove the repeats from the other files, leaving a link to the kept one so each file still reads complete. | The six slides shared by Roadmap.pdf and Sales-deck.pdf are stored once. Sales-deck.pdf points to them and still shows all its slides. | Implied |
| 8.10 | Before a file is replaced by a smaller version or has parts removed, its content owner is told and can mark it as important first. | Before Kickoff.mp4 is replaced, the presenter gets a notice and can mark it as important to keep the video. | Added |

### 9. See the savings

Priority: core. Who: storage admin.

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| 9.1 | The tool shows size before and after, and the percentage saved, per file and in total. | "Kickoff.mp4: 1 GB before, 2 MB after, over 99% saved. In total: 1,044 MB before, 34 MB after, 97% saved." | Stated |
| 9.2 | It splits the savings by cause: shrinking, duplicate files, repeated parts. | "Of the 1,010 MB saved: 998 MB from shrinking the recording, 12 MB from removing the duplicate file." | Implied |
| 9.3 | It shows the expected savings before anything is deleted. | Before the admin approves anything: "This clean-up would free 1,010 MB." | Added |
| 9.4 | The savings count the space taken by the smaller versions and by the tool's own data. | The 2 MB smaller version of the recording counts as used space. So does the tool's own search data. | Implied |

### 10. Search and ask

Priority: core. Who: general users.

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| 10.1 | A user can type anything in one place: a keyword, a subject, a question or a request. The tool handles it across recordings and documents together. | A keyword: "launch date". A question: "When is the launch?" A request: "Summarise the kickoff meeting." | Stated |
| 10.2 | A result shows the matching passage and where it is: the moment in a recording with its slide, or the slide or page in a document. | "Kickoff.mp4, 00:42:10, slide 14: The launch moves to the second quarter." | Stated |
| 10.3 | It finds exact words, like searching inside a document, and also relevant content when the wording differs from what was typed. | Searching "launch date" also finds the passage that says "we go live in the second quarter". | Implied |
| 10.4 | Search still works on shrunk content after the original is gone. | After Kickoff.mp4 is deleted, searching "launch date" still finds the passage in its smaller version. | Implied |
| 10.5 | For a question or request, it gives an answer built from the content of recordings and documents, like a chatbot. | Asked "When is the launch?", it answers "The second quarter, according to the kickoff meeting." | Added |
| 10.6 | Every answer shows the passages it came from, and says so when the content does not hold an answer. | The answer above shows its source: Kickoff.mp4, 00:42:10. Asked about a subject no file covers, it says it found nothing. | Added |

### 11. Use a smaller version

Priority: next. Who: general users.

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| 11.1 | A user can open a shrunk recording and read the text alongside the slides, in order. | Someone opens the smaller version of Kickoff.mp4 and reads slide 1 with what was said during it, then slide 2, and so on. | Implied |
| 11.2 | Choosing a slide shows the text spoken during it, and choosing text shows its slide. | Choosing slide 14 shows what was said from 00:41:30. Choosing that sentence shows slide 14. | Implied |
| 11.3 | A user can open a shrunk presentation or document and see all of its content. | Someone opens the smaller version of a PDF and sees every page, as in the original. | Implied |

### 12. Get clean data

Priority: core. Who: AI and data team.

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| 12.1 | The tool provides the content of recordings and documents as structured data: the words, and for each part the slide, time and speaker it belongs to. | One piece of data: the sentence "The launch moves to the second quarter", with slide 14, time 00:42:10 and Speaker 1. | Stated |
| 12.2 | Every piece carries where it came from: which file, where in it, date and owner. | The same piece also says: from Kickoff.mp4, recorded in January, owned by the presenter. | Implied |
| 12.3 | The data can be taken out in a common open format that other programs can read, such as JSON. No single format is fixed. | The AI team takes the kickoff's content as a JSON file and loads it into their own tools. | Implied |
| 12.4 | The same content is not handed over twice. | A slide that appears in both Roadmap.pdf and Sales-deck.pdf is included once, with both files named as where it appears. | Added |

## Non-functional requirements

A non-functional requirement is not a feature. It says how well the tool must do its job, and what it must never do. There are 25, in seven groups. The Basis column means the same as in the functional requirements, and each requirement has an example using the same five files.

Three of these matter most for this challenge:

- **N1.1 Nothing is lost.** Ericsson's challenge text says this directly: the tool must free up storage "without losing information".
- **N2.1 Files are not sent outside the organisation to be processed.** Ericsson does not say this directly. It is how we read their note that the challenge "can be solved without sharing sensitive data". We will ask at kickoff.
- **N5.1 The tool must be worth its cost.** Running it costs money, mainly computing power to turn recordings into text. That must be less than the money saved on storage. Ericsson's text asks for keeping information "at minimum cost", and this is how we read it.

Three others cannot be tested until we pick a number for them, after trying real recordings: how accurate the text must be (N3.1), how long processing may take (N4.1), and how fast search must answer (N4.2).

### 1. Nothing is lost

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| N1.1 | The tool never proposes deleting the only copy of any information. Only the storage admin can choose to delete it, after a warning that its content is gone for good. | A leaver's file that exists nowhere else is never proposed for deletion. The admin changes its proposal to delete and sees "This is the only copy: once it is deleted, its content is gone for good." | Stated |
| N1.2 | A smaller version keeps everything a person needs from the original: every word spoken and every slide shown. | The smaller version of Kickoff.mp4 has the full text and all 40 slides. What is left out is the sound and the moving picture. | Stated |
| N1.3 | Two files are called duplicates only when their content is exactly the same. The tool never guesses. | Roadmap.pdf and Roadmap-v2.pdf look almost the same, but three slides differ, so they are not duplicates. | Implied |
| N1.4 | Every deletion can be traced: what was deleted, when, who approved it and why. | "Roadmap (1).pdf deleted on 12 March. Approved by the admin. Reason: exact copy of Roadmap.pdf." | Added |
| N1.5 | Scanning, finding and processing only read files. Nothing is changed or removed until clean-up. | After scanning and processing, every file is still exactly where and how it was. | Added |
| N1.6 | An original is removed only after its smaller version has been made and checked. | Kickoff.mp4 is offered for deletion only once its text covers the whole two hours and all its slides are captured. | Implied |

### 2. Privacy and security

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| N2.1 | The organisation's files are processed inside its own systems. They are not sent to an outside service unless the organisation allows it. | Turning Kickoff.mp4 into text runs on the organisation's own computers, not on an online service. | Implied |
| N2.2 | In search and answers, people only see content they were already allowed to see. | Someone who cannot open the HR folder never gets search results or answers from files in it. | Added |
| N2.3 | Naming speakers and keeping voice samples can be switched off. | An organisation that does not want people identified gets the text without speaker names. | Added |
| N2.4 | The tool can follow rules on how long content must be kept. | If financial records must be kept for seven years, the tool does not propose deleting one that is three years old. | Implied |

### 3. Quality of results

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| N3.1 | The text of a recording is accurate enough to be read and searched in place of the video. | A target to be set after testing, for example "at least 95 words in 100 correct". | Implied |
| N3.2 | Every slide shown is captured once: none missed, none stored many times. | A slide that stays on screen for ten minutes is stored as one image, not hundreds. | Implied |
| N3.3 | Answers are built only from the content, never invented. | Asked about a decision no file mentions, the tool says it found nothing. It does not make up an answer. | Added |
| N3.4 | Optional for now: recordings in more than one language are handled. | A meeting held partly in Swedish and partly in English is turned into text in both languages. | Added |

### 4. Speed and scale

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| N4.1 | Processing a recording takes less time than the recording lasts. | The 2-hour Kickoff.mp4 is processed in under 2 hours. The exact target is set after testing. | Added |
| N4.2 | A search or an answer comes back within a few seconds. | A target to be set after testing, for example "under 5 seconds". | Added |
| N4.3 | The tool copes with a whole organisation's storage, not just one folder. | It works on millions of files across many sites, not only the five files in this example. | Implied |
| N4.4 | A long job can be stopped and resumed, and one bad file does not stop the rest. | Processing 500 recordings is paused overnight and continues the next day. One damaged video is skipped and reported. | Added |

### 5. Cost

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| N5.1 | The money spent on running the tool is less than the money saved on storage. | If turning a recording into text costs more in computing than storing the video would, shrinking it is not worth doing. | Implied |
| N5.2 | Savings are calculated the same way every time, so the numbers can be compared. | Always size before minus size after, divided by size before. In the example: 1,044 minus 34, divided by 1,044, is 97%. | Implied |
| N5.3 | The same content is never processed twice. | Roadmap (1).pdf is an exact copy of Roadmap.pdf, so only one of them is processed. | Added |

### 6. General and future-proof

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| N6.1 | The tool is not tied to one organisation or storage system. New kinds of source can be added without changing the rest. | It reads from a folder today. Reading from a cloud storage service is added later, and search and clean-up work the same. | Added |
| N6.2 | Data is kept in open formats, so it can move to other tools and be used by future AI. | Text as plain text or JSON and slides as ordinary image files, not a format only this tool can read. | Implied |
| N6.3 | New types of content can be added later. | Audio-only recordings, spreadsheets or emails. | Added |

### 7. Ease of use

| ID | Requirement | Example | Basis |
|--------|----------------------------------------|----------------------------------------|------------|
| N7.1 | A storage admin can run a clean-up without training. | The tool leads the admin through the steps: choose places, see what was found, review the proposals, approve. | Added |

## Design: first picture

This is a first picture of how the app works inside. It is a draft that the team has not reviewed yet.

![How the app works inside](design.png)

How to read it:

- The storage admin's work runs along the top row of the app, from Scanner to Clean-up. Files are read where they are, and Clean-up removes only what was approved.
- Every step writes what it learns into the Catalogue. This is the app's own record of every file, every slide and how they connect.
- Search and ask, Viewer, Export and Savings only read from the Catalogue.
- Rules, and the content owners' "important" marks, limit what Clean-up may propose.

The diagram is drawn with PlantUML from a short text file, so it is easy to change and draw again. The file is "design.puml".

## Technical choices (draft)

This is the proposed tool for each job. It is a draft that the team has not gone through yet. Each choice has its main alternative, so it can be challenged.

The choices were checked against the latest tools on 11 November 2026. Every option we looked at, with its source, is in the research notes: [research-notes.md](research-notes.md).

For now everything runs on one laptop. A desktop PC with a graphics card can take over the heavy processing later, without changing these choices.

### The app itself

| Job | Tool | Why this one | Main alternative |
|--------------------|--------------------|----------------------------------|--------------------------|
| The program that does the work | Python with FastAPI | All the processing tools below are Python libraries, and the team has used FastAPI before. The heavy work runs inside tools written in C and C++, so Python's own speed matters little. | Rust or C++. Faster for walking through millions of files, but much slower to build in. |
| The screens | React | The team has used it before. | Plain web pages made by the server: simpler, but less polished. |
| The catalogue | SQLite | A database in a single file. Nothing to install or keep running, and the file is easy to copy to another machine. | PostgreSQL. It is better for many users at once, but needs a server running. |

### Reading files

| Job | Tool | Why this one | Main alternative |
|--------------------|--------------------|----------------------------------|--------------------------|
| Fingerprint of a whole file | SHA-256 | A standard way to turn a file's content into a short code. Two different files practically never get the same code. | BLAKE3, which is faster on large files. Worth switching only if fingerprinting becomes the slow step. |
| Reading PDFs | PyMuPDF | One library gives each page's text, a picture of the page, and details such as author and date. It is fast on normal PDFs. | Docling, MinerU or Marker. They understand difficult or scanned PDFs better, but are much heavier. |
| Reading PowerPoint files | MarkItDown | Microsoft's open tool for Office files. | Converting the file to PDF first. |
| "Looks the same" fingerprint | Perceptual hash, through the imagehash library | A code that stays nearly the same when a picture changes slightly. A slide seen in a video and the same slide in a PDF get nearly the same code. | PDQ, a similar code made by Meta. |
| Confirming two pictures show the same slide | Picture comparison with EmbeddingGemma 2 | Used only when two fingerprints are close but not equal. It copes better with blurry video than a fingerprint does. | Comparing the words only. |
| Finding nearly-the-same text | MinHash | A standard way to find texts that share most of their words, such as a slide where one date changed. | SimHash, which scored lower in the test we found. |
| Reading text on pictures | Tesseract | Slides are clean printed text, which it handles well. | GLM-OCR or PaddleOCR-VL. These newer small AI models are more accurate and can also describe a slide's layout. |
| Storing slide pictures | WebP, with no loss of quality | Keeps text sharp and is usually smaller than PNG. | PNG, which is larger. AVIF, which is smaller but slow to make. JPEG blurs text. |
| Shrinking PDFs | Ghostscript | Saves a PDF again with smaller pictures. | qpdf, which tidies the file without touching picture quality, but saves less. |

### Understanding recordings

| Job | Tool | Why this one | Main alternative |
|--------------------|--------------------|----------------------------------|--------------------------|
| Checking a recording and taking out the sound | ffprobe and ffmpeg | The standard tools for this. | PyAV, ffmpeg's engine used from inside Python. |
| Speech to text (needs a trial) | Whisper large-v3-turbo by default, Parakeet v3 where speed matters. English only for now. | The engine can be swapped. Parakeet is much faster on English. Swedish comes later, with KB-Whisper: Whisper retrained on Swedish by Sweden's National Library, whose makers report about 47% fewer word errors on Swedish. | The newest leaders on the public leaderboard, such as Nemotron 3.5 Transcribe and Qwen3-ASR, which are aimed at NVIDIA hardware. Or an online service, which is not allowed until Ericsson says so. |
| Finding the slides (needs a trial) | PySceneDetect, with a change test of our own | Reads the recording directly and gives the start and end of each stretch where the slide stays the same, so no picture files are saved. Our change test counts changed pixels, because PySceneDetect's built-in tests miss small text changes. It can ignore everything outside the slide area and has a minimum stretch length. Open source under the BSD licence. | ffmpeg's freezedetect, slidegeist, or our own loop comparing one picture per second. |
| Spotting a speaker with no slide | OpenCV's face detection, plus Tesseract | A stretch counts as "speaker only" when faces cover much of the picture and almost no text is found. The idea comes from vid2slides. | Treating such stretches as ordinary slides. |
| Finding the same slide in the catalogue (needs a trial) | Perceptual hash, then picture comparison, then the words | Searches every processed PDF and every earlier recording, not only the recording's own PDF. Three checks, from the cheapest to the most careful, and the words must agree before two slides count as the same. If the app is not sure, it keeps the picture. | slide-lecture-sync, which matches a recording against one given PDF. |
| Keeping the sound (level B) | Opus, at about 16 to 24 kbit per second | The standard open format for speech. Two hours take about 14 to 22 MB. | Not keeping the sound (level A). |
| Keeping a smaller video (level C) | AV1, through ffmpeg | For recordings that must stay as video. | H.265, an older format that more players support. |
| Speaker names | pyannote Community-1, through WhisperX | The main open tool for telling speakers apart. Left for last. | Leaving speakers out. |

### Search and answers

| Job | Tool | Why this one | Main alternative |
|--------------------|--------------------|----------------------------------|--------------------------|
| Keyword search | SQLite's built-in text search | It is already part of the catalogue. | A separate search engine, which is far more than this needs. |
| Search by meaning (needs a trial) | EmbeddingGemma 2 | A new open model from Google (October 2026). It is small, and it puts text and pictures in one space, so a typed question can find a slide picture. | Qwen3-Embedding, the usual pick for text alone. We found no public test scores for EmbeddingGemma 2 yet, so we compare the two ourselves. |
| Storing the numbers for search by meaning | sqlite-vec | An add-on to SQLite, so everything stays in the one catalogue file. | LanceDB or Qdrant, which are built for far larger collections. |
| Putting the best results first | Nothing at first | Added only if our test shows that the right piece is found but ranked low. | A reranker model such as BGE-reranker-v2-m3. |
| Answering questions | A local language model, through Ollama | Keeps all content on the laptop. llama3.1 is installed, and Gemma 4 is the next one to try. | A hosted model: stronger answers, but content leaves the machine. |

### Choices that need a trial

These are marked "needs a trial" above. We cannot be sure of them until they run on Ericsson's real recordings:

- **Speech to text:** the time taken and the errors of each of the two engines on English recordings, especially with accents.
- **Finding and matching the slides:** how well PySceneDetect finds the slide changes, and how many slides are matched to the right slide in the catalogue. Animations, a presenter's camera in the corner, video compression and window borders can all fool it.
- **Search by meaning:** how often the right piece is found, for EmbeddingGemma 2 against Qwen3-Embedding.

### What has to be installed on the laptop

- ffmpeg.
- The Python libraries: PyMuPDF, MarkItDown, faster-whisper, PySceneDetect, OpenCV, imagehash and sqlite-vec.
- The model files, each downloaded once: Whisper and EmbeddingGemma 2.

Tesseract, Ghostscript, Ollama with a language model, Python, Node and Docker are already installed.

### Also looked at

- **czkawka and fclones:** open-source tools that find duplicate, empty and broken files. They look at whole files and not inside them, so they cannot be the base of the app. We can run one on the same folders to check our own duplicate results. fclones was the fastest in the published tests we found.
- **One AI model that watches the whole video:** the open models that run locally usually look at only 16 to 32 pictures per video, so they would miss most slides in a two-hour recording.

## Video processing (draft)

This is the current focus. It shows how one recording becomes a smaller version. It is a proposal from the research and is not agreed yet.

![How one recording is processed](video-processing.png)

1. **A recording comes in.** ffprobe checks it, and ffmpeg takes out the sound. No pictures are saved: step 3 reads them straight from the recording.
2. **The sound becomes text.** faster-whisper, running Whisper large-v3-turbo, turns the speech into text, with the time of each sentence. We handle English only for now. Swedish comes later. Who is speaking is labelled later, with pyannote.
3. **The pictures become slides.** PySceneDetect reads the recording and finds the stretches where the slide stays the same, and one picture is taken late in each stretch. Blank screens are dropped, and stretches that show only a speaker are marked. Each remaining slide is then looked for in the catalogue: earlier in the same recording, in every processed PDF and in every earlier recording. A match adds a time span to the slide already there and saves no picture, and a PDF slide's text comes from the PDF. A slide found nowhere is saved as a picture, its text is read, and it is added to the catalogue.
4. **Text and slides are joined.** Each sentence is linked to the slide that was on screen when it was said. With no sound, the result is slides only; with no pictures, sentences only.
5. **The smaller version is built** at one of the three levels below, saved to the catalogue and added to search. The original recording stays until clean-up is approved.

The diagram is drawn with PlantUML. The file is "video-processing.puml".

### Three levels of smaller version

Sizes are for a two-hour recording that starts at 1 GB.

| Level | What is kept | Size | Good for |
|-----|----------------------------|--------------------|------------------------------|
| A | Text and slides | About 2 MB, the figure in Ericsson's brief | The largest saving |
| B | Level A plus the sound, compressed for speech | About 14 to 22 MB, our own calculation | People can still listen, and the voices are kept. It still saves about 98%. |
| C | A smaller video | Not known until measured | Recordings that must stay as video, such as a software demonstration |

Playing the slides of level B in time with its sound comes close to the original recording. That is one answer to the brief's question of whether a recording can be recreated as a video.

### What to measure first

- The two speech engines on the same English recording: time taken and errors.
- How well PySceneDetect finds the slide changes, and how long it takes on a two-hour recording.
- How many slides are matched to the right slide in the catalogue.
- The real size of levels A, B and C.

### Step 1 in detail: checking the recording and taking out the sound

This zooms in on the first box of the diagram above. It is a proposal.

![Step 1 in detail](video-processing-1-extract.png)

1. **Read the file's details** with ffprobe: how long it is, the size of its picture, which sound tracks it has, and whether it carries a subtitle track, which step 2 can use as the transcript. A file that cannot be read is marked "cannot open" and shown to the admin.
2. **Save the sound as a plain sound file** with ffmpeg: the main sound track, one channel, 16,000 samples per second. This is the form speech-to-text engines expect. It takes about 230 MB for two hours and is deleted after speech to text.
3. **Note in the catalogue what was made,** so that a stopped job can continue where it left off.

No pictures are taken out in this step. PySceneDetect reads them straight from the recording in step 3, so no picture files are written.

A recording with no sound skips speech to text, and one with no pictures skips step 3.

The diagram's file is "video-processing-1-extract.puml".

#### Choices in this step, and their alternatives

| Choice | What we picked | Alternatives |
|----------------|--------------------------|--------------------------------------------------------|
| The tools | ffprobe and ffmpeg, run as separate programs | PyAV: ffmpeg's engine used from inside Python. ffmpeg 8's own speech-to-text filter: one tool for two steps, but it needs a special build and ties us to one engine. |
| Form of the sound | A plain sound file (WAV) | FLAC: the same sound in a smaller file. No file at all: faster-whisper can read the recording directly, but other engines such as Parakeet cannot, so this would tie us to one engine. |
| The pictures | Not taken out here, but read directly in step 3 | Saving one small picture per second: about 7,200 files and 100 to 200 MB for two hours. Easier to check by eye, but it uses disk space for nothing. |

#### What this step has to cope with

- A recording with several sound tracks: take the main one.
- A job that was stopped halfway: continue from where it stopped.
- Little free disk space: the sound file is deleted as soon as speech to text has used it.

How long this step takes on the laptop is not known yet, because ffmpeg is not installed. Taking out the sound is usually quick, but it has to be measured.

### Step 2 in detail: turning speech into text

This zooms in on the second box of the diagram above. It is a proposal, and it handles English only for now.

![Step 2 in detail](video-processing-2-speech.png)

Some newer recordings already have a transcript, because transcription was switched on during the meeting. That transcript is used, as requirement 3.9 says, and only needs splitting into sentences. Step 1 notes whether the recording carries one as a subtitle track. Otherwise:

1. **Find where someone is speaking,** and skip silence and music. faster-whisper has a speech detector built in, Silero VAD. This matters because Whisper tends to invent text during long silences.
2. **Turn the speech into text** with faster-whisper running Whisper large-v3-turbo. The sound is read in windows of about 30 seconds. Each window is read without the previous window's text, so one mistake is not repeated through the rest of the recording.
3. **Note the time of each word,** so a sentence can later be placed exactly on its slide.
4. **Remove obvious mistakes:** the same sentence repeated many times, or text where nobody spoke. Parts the engine is unsure about are marked, not removed.
5. **Split the text into sentences,** each with its start and end time.
6. **Label who is speaking,** later: each sentence gets a speaker, such as "Speaker 1", or a name where it is known. This uses pyannote Community-1, through WhisperX, and is left for last. A transcript that already names its speakers keeps those names.
7. **Save the sentences to the catalogue** as structured data (JSON), then delete the sound file. The brief estimates about 50 KB of text for two hours.

The diagram's file is "video-processing-2-speech.puml".

#### Choices in this step, and their alternatives

| Choice | What we picked | Alternatives |
|----------------|--------------------------|--------------------------------------------------------|
| The engine | faster-whisper running Whisper large-v3-turbo | Parakeet v3, through parakeet-mlx on the Mac: much faster on English, and compared in the trial. mlx-whisper: the same Whisper model on the Mac's graphics chip, faster on this laptop but Mac only. whisper.cpp. ffmpeg 8's own Whisper filter. The newest leaderboard models, such as Nemotron 3.5 Transcribe, which are aimed at NVIDIA hardware. |
| Skipping silence | Silero VAD, built into faster-whisper | No speech detector: simpler, but text gets invented in silences. |
| Word times | faster-whisper's own | WhisperX: lines each word up with the sound more precisely, and can add speaker names later. |
| Speed | Several windows at once, using faster-whisper's batched mode | One window at a time, which is slower. |
| Who is speaking | Later: pyannote Community-1, through WhisperX | Leaving speakers out. NeMo's speaker tools, which need NVIDIA hardware. |
| Existing transcripts | Used when present | Always transcribing: one consistent quality, but slower. |
| Output | Sentences with times, as JSON | Subtitle files (SRT or VTT), the standard video players read. They can be made from the JSON when needed. |

#### What this step has to cope with

| Case | What happens |
|----------------------------|--------------------------------------------------|
| Long silence or music | The speech detector skips it, so no text is invented. |
| The same sentence repeated over and over | Removed in pass 4. Reading each window without the previous window's text makes it rarer. |
| Quiet or distant speech | The speech detector may take it for silence. Its sensitivity has to be tuned. |
| Product names and technical terms | Whisper accepts a short starting prompt, so words from the slides' text can be given as hints. To be tried. |
| Several people talking at once | The text may mix them. Telling speakers apart comes later, with pyannote. |
| A recording that is not in English | Not handled for now. |
| A job that was stopped halfway | It continues from the last finished window. |

How long this step takes on the laptop is the biggest unknown. On a Mac, faster-whisper uses only the processor. One source puts it at roughly 8 to 12 times faster than real time, which would be about 10 to 15 minutes for two hours. The trial measures it, against Parakeet.

Numbers to tune: the speech detector's sensitivity, and when a sentence counts as repeated.

### Step 3 in detail: from a recording to one picture per slide

This zooms in on how the pictures of a recording become slides, without keeping any repeats. It is a proposal.

![Step 3 in detail](video-processing-3-slides.png)

The recording is read once. Pictures are only held in memory, and the only ones saved are slides found nowhere in the catalogue. Three passes decide what stays:

1. **Find the stretches where the slide stays the same.** First the app finds the slide area. It looks at about 30 points spread over the recording. What changes between points is the slide; what never changes is menus, borders and background; what moves within half a second, or keeps showing a face, is live video such as a webcam, and is ignored. The slide's edges are then found around the changing area. Then PySceneDetect scans the recording inside that area and gives the start and end time of each stretch. Its built-in change tests average over the whole picture and miss small text changes on white slides, so the change test is our own: it counts the pixels that changed, so a slide where only a number changes still starts a new stretch. A stretch shorter than 3 seconds is merged away: that is usually an animation, a window switch or a mouse pointer passing. A stretch longer than 2 minutes is checked again every 2 minutes, so a whiteboard drawn slowly is not missed. Pieces that turn out to show the same thing are joined again in pass 3. For each stretch, one full-size picture is taken 0.5 seconds before it ends, so a slide whose points appear one by one is complete. When the points appear more than 3 seconds apart, each step becomes its own stretch; a step whose words all appear in the next stretch is joined to it, so only the complete slide is kept.
2. **Drop blank screens, and mark stretches that show only a speaker.** A black or white screen, or the loading picture before screen sharing starts, has almost even brightness. It is dropped and keeps nothing. This is checked on the whole picture, before any borders are removed: otherwise a black screen with a small "Connecting..." text could be cropped down to that text and kept as a slide. Then any black borders around the slide are removed, so it matches other copies better. In a meeting where nobody shares a screen, the picture is just faces. A stretch counts as "speaker only" when faces cover much of the picture and almost no text is found on it. It keeps a small picture and goes no further. A slide showing photos of people still has text, so it is not mistaken for a speaker.
3. **Look for the same slide in the catalogue.** The search covers slides shown earlier in this recording, every processed PDF and every earlier recording, not only the PDF that belongs to this recording. Three checks run from the cheapest to the most careful: fingerprint, then picture comparison, then the words. A slide counts as the same only when the words agree too, so two slides with the same template but different numbers, such as a Q1 and a Q2 budget slide, are never merged. Every fingerprint in the catalogue is compared at once, so no matching slide is missed, and this stays fast even across a whole organisation's slides.
    - **Found:** the new time span is added to the slide already in the catalogue, and no picture is saved. A PDF slide's text comes from the PDF. Each slide counts how many recordings and documents use it.
    - **Not found:** the picture is saved as WebP, its text is read with Tesseract, and it is added to the catalogue as a new slide. A screen full of code or terminal text, recognised by its dark background and dense fine detail, is saved with settings that keep small text sharp.

For this to work, PDFs are processed before recordings, so their slides are already in the catalogue when a recording is searched.

For the example recording, Kickoff.mp4: about 40 to 60 stretches, then 40 slides. With Roadmap.pdf already processed, all 40 are found in the catalogue, so they become 40 time spans and no stored pictures.

The diagram's file is "video-processing-3-slides.puml".

#### Tools for this step

| Pass | Tool | Why |
|--------------------|------------------------------|----------------------------------------------|
| Finding the slide area | OpenCV | About 30 sample points: what changes between them is the slide, what moves within half a second or keeps showing a face is live video and is ignored, and the slide's edges are found around the changing area. A fixed area would fail, because recordings have different layouts. |
| Finding the stretches | PySceneDetect, with a change test of our own | PySceneDetect reads the recording directly, ignores everything outside the slide area and gives start and end times. Its built-in change tests average over the whole picture and miss small text changes, so ours counts changed pixels. It writes a spreadsheet of its numbers for tuning. |
| Spotting blank screens, and removing black borders | OpenCV | A blank screen has almost even brightness. Black borders are the dark edges around the slide. |
| Spotting a speaker with no slide | OpenCV's face detection, plus Tesseract | The idea comes from vid2slides. Requiring almost no text avoids dropping slides that show photos of people. |
| Spotting screens of code or terminal text | OpenCV | A dark background with dense fine detail. |
| The first check in the catalogue search | imagehash | The Python library for picture fingerprints. |
| Looking up fingerprints quickly | numpy | Every fingerprint is compared at once. Unlike an index split into parts, this never misses a match, and it stays fast for tens of thousands of slides. |
| Comparing pictures more carefully | EmbeddingGemma 2 | Used only when two fingerprints are close but not equal. |
| Comparing the words | PyMuPDF for a PDF's text, Tesseract for a picture's | Decides between slides that look alike but say different things. |
| Joining build steps | Our own code | A stretch whose words all appear in the next stretch is a step of the same slide. |

Alternatives for finding the stretches: ffmpeg's freezedetect, which reports where the picture stops changing; slidegeist, which gives slides and a transcript in one go; or our own loop comparing one picture per second. We run slidegeist on the same sample as a baseline.

#### What this step has to cope with

| Case | What happens |
|----------------------------|--------------------------------------------------|
| A slide whose points appear one by one | The picture is taken 0.5 seconds before the stretch ends, so it is complete. Steps more than 3 seconds apart are joined to the complete slide. |
| The presenter's camera in a corner, or a meeting toolbar | Only the slide area is compared, so movement outside it does not count as a change. A camera inside the slide area is ignored as live video. |
| A meeting where nobody shares a screen | The stretch is marked "speaker only". |
| A black or white screen, or the loading picture before screen sharing starts | It is dropped and keeps nothing. |
| A black screen with a small "Connecting..." text or a mouse pointer | It is checked as blank before borders are removed, so it is dropped. |
| A video playing inside a slide | The picture keeps changing, which gives many short stretches in a row. The app joins them into one stretch, keeps at most one picture every few seconds, and marks it as moving content. |
| Going back to an earlier slide | Pass 3 finds it in the catalogue and adds the new time span. |
| The same slide shown in another meeting, or kept in another PDF | Pass 3 finds it, so it is stored once for the whole organisation. |
| Two slides with the same template but different numbers | Their words differ, so they are kept as two slides. |
| Two slides that differ only slightly | They are kept apart if their words or fingerprints differ enough. Where the line lies has to be tuned. |
| A whiteboard drawn slowly | No sudden change is detected, so stretches longer than 2 minutes are checked again every 2 minutes. |
| A 4:3 slide shown on a wide screen, with black bars at the sides | The black borders are removed before matching, so the slide matches other copies better. |
| A screen of code or terminal text | It is saved with settings that keep small text sharp. |

#### Things to know before building

- PySceneDetect can skip pictures to go faster, but its own documentation advises against it except for very high frame rates, because a briefly shown slide can be missed. We do not skip.
- How long a scan takes is not known. One user reported about 20 minutes for an 80-minute video in the H.265 format. We measure it on the laptop.
- PySceneDetect uses OpenCV, and its faster video reader brings a second copy of ffmpeg's libraries. When we installed both on the Mac, macOS warned that this may cause crashes. If it does, PySceneDetect can read the video through OpenCV alone.

Numbers to tune on real recordings: the change test's thresholds, the slide-area rules, the 3-second minimum, how close two fingerprints and two pictures must be before the words are compared, how much the words may differ for two slides to count as the same, how much of the picture faces must cover for "speaker only", how even the brightness must be to count as a blank screen, and how often long stretches are checked again.

## How search will work (draft)

- **Content is cut into pieces, one per slide.** A piece holds the slide's own text plus everything said while it was on screen. When a slide stays up for a long time, the piece is split where a sentence ends.
- **Each piece and each slide picture is turned into numbers** by the search model, so that similar meanings land close together.
- **A question is answered from the 5 to 10 closest pieces.** The language model may use only those pieces and must name them as sources. If nothing matches well, the app says "not found".
- **We test search with made-up questions.** The language model writes one question for each piece. We then count how often search finds that piece first, in the top 5 and in the top 10. This gives a number for the pitch.

These ideas follow a public demonstration by Sam Witteveen, "Building a Video RAG with EmbeddingGemma2". On 15 videos, his search found the right piece first about 60% of the time, and within the top 10 about 87% of the time. Text alone was his strongest single signal.

## Kickoff questions

Questions to ask Ericsson and the organisers at the kickoff on 13 November 2026. Tick them off as they are answered, and add your own.

- [ ] Who would use the tool day to day, and who decides what gets deleted?
- [ ] Who handles a leaver's files today?
- [ ] Who administers Ericsson Play, and do they have the same storage problem as SharePoint site owners?
- [ ] Do the people who speak in recordings get a say in speaker identification and voice samples?
- [ ] Who would want a recording recreated as a video, and what for?
- [ ] What does "without sharing sensitive data" allow, and who decides? May the sample files be sent to cloud services?
- [ ] Which types of recording should not be reduced to text and frames?
- [ ] What is the voice sample for?
- [ ] May we bring code written before the event?
- [ ] Who decides whether a document is important: the storage admin, or the person responsible for the content?
- [ ] Where should the smaller version of a recording live: in place of the original, or in a separate store?
- [ ] How accurate must the text of a recording be before the video can be removed?

<!-- landscape -->

## Appendix: background from the Ericsson brief

This is the first reading of the Ericsson brief, written before we generalised. The agreed stakeholders and use cases were condensed from it and have changed since. The numbering here (R1 to R9, UC1 to UC14) is separate from the agreed lists.

Source: the Ericsson challenge brief (PDF, 3 pages) and the [event page](https://www.campor.co/hackathon).

### Roles and goals

Each goal is what that role wants from the tool. The Basis column says whether the brief states it or it is inferred.

| ID | Role | Goal | Where the brief says it | Basis |
|-----|------------------|------------------------------|------------------------------|-----------------|
| R1 | Site administrators and owners | Free storage on a site that has reached its limit without permanently losing the information in the files. | "had to start deleting content from SharePoint sites when they reached maximum storage" | Role and goal stated |
| R2 | Content producers: presenters, meeting and course organisers | Have recordings and presentations kept for longer in a smaller form instead of deleted, and faster to share and upload. | "highly informative content is often deleted for lack of storage" | Role inferred, goal stated |
| R3 | Employees looking for information | Search for a subject and get the matching text with the slide shown at that moment, so old recordings stay usable. | "stay accessible to employees"; "A search for a subject returns the matching frame and text" | Role and goal stated |
| R4 | Employees who copy documents between systems | Keep access to the documents they rely on when their own copy is removed as a duplicate. | "downloaded to laptops and uploaded again to different people's OneDrives, which creates duplicates" | Goal inferred: the brief says what they do, not what they want |
| R5 | Teams building internal AI agents and models | Get recordings and documents as clean text and data a model can consume, so agents get stronger and models have new data to learn from. | "Deleted files can no longer be used as training data for future AI models" | Role inferred, goal stated |
| R6 | Whoever handles a leaver's files | Have a leaver's files analysed and compared with existing copies, and delete only those that already exist elsewhere. | "their files should be analysed, compared with existing copies and deleted only if a duplicate already exists" | Role inferred, goal stated |
| R7 | Whoever pays for storage and enforces the storage rules | Keep the same information in far less storage at minimum cost, so limits are met and costs fall. | "keep their information at minimum cost"; "As regulations were enforced" | Role inferred, goal stated |
| R8 | Document owners, who keep the official version | Have copies, revisions and video frames of a slide point back to one official document, identified by document number and revision. | "identified and linked to a single source of truth"; "metadata such as document number, revision, author and date" | Role inferred, goal implied by the use cases |
| R9 | Ericsson's challenge owners and the jury | See a working answer that covers the five pitch items: use cases, technical solution, scenario-based % savings, data strategy, open problems. | "What to present in the final pitch"; the event page says the jury weighs the problem, how the solution works, how far the team got, and value and potential | Role and goal stated |

#### Which role is which

The site administrator or owner (R1) is the primary user; the other roles use the tool's output, pay for it, are affected by it, or judge it. This is a call made from the brief, to confirm at kickoff.

| Type | Roles | Why, from the brief |
|----------------------|--------------------------|----------------------------------------------------|
| Primary user: runs the tool | R1 Site administrators and owners | The only role the brief shows forced to act by the problem: they "had to start deleting content" when sites filled up. The challenge statement is written from their seat: "clean out large files but still keep their information". |
| Second operator: one scenario | R6 Whoever handles a leaver's files | Runs the same duplicate check, only when someone leaves. |
| Secondary users: use what the tool leaves behind | R3 Employees looking for information; R5 Teams building internal AI | They are the brief's second issue, data activation: "make content searchable and consumable by AI". They never run a clean-up. |
| Sponsor: decides if it is worth it | R7 Whoever pays for storage and enforces the rules | Their measure is cost and volume: "at minimum cost". Pitch item 3, percentage savings, is their number. |
| Affected: the tool acts on their content | R2 Content producers; R4 Employees who copy documents; R8 Document owners | Their files are what gets converted, deduplicated or linked. The tool must not leave them worse off. |
| Judge | R9 Ericsson's challenge owners and the jury | They score the result against the five pitch items. |

### Coverage check: roles

Every problem and use case in the brief maps to at least one role, except one use case that has no named beneficiary. Three groups the brief touches have no role yet: the people who speak in recordings, whoever owns the sensitive-data rule, and Ericsson Play's administrators.

| Part of the brief | Roles | Result |
|---------------------------------------------|-------------|------------------------------------------|
| Challenge statement: free storage, keep the information, minimum cost | R1, R7 | Covered |
| Storage reduction: video to text and key frames, find duplicates | R1, R7 | Covered |
| Data activation: searchable and consumable by AI | R3, R5 | Covered |
| A leaver's files deleted only if a duplicate exists | R6 | Covered |
| Background: content produced, then deleted for lack of space | R1, R2 | Covered |
| Background: documents copied to laptops and OneDrives | R4 | Covered, goal inferred |
| Background: regulation, cost, lost training data | R5, R7 | Covered |
| Use cases: transcript, speakers identified, voice sample | R3, R5 | Partly: the people who speak in recordings are not a role |
| Use cases: slide frames, levels 1 to 5 | R5, R7, R8 | Covered |
| Use cases: time-linked text, search returns frame and text | R3 | Covered |
| Use case: recreate the recording as a video | None | Gap: the brief names no one who wants this |
| Documents: duplicates, slide hashes, revisions | R6, R7, R8 | Covered |
| Pitch items and judging | R9 | Covered |
| Ericsson's note: no sharing of sensitive data | None | Not a goal: a constraint with no named owner |
| Figures, transcript facts, sample material | None | Not goals: facts for the requirements step |

#### What the check found

- R8 was added during this check. "Single source of truth" and the revision metadata imply someone who owns the official document.
- People who speak in recordings have no role. Speaker identification and voice samples concern them directly, and the brief does not give their view.
- Nobody is named as owner of the "no sensitive data shared" rule. It belongs in the non-functional requirements either way.
- The brief names three systems but an administrator for only one. SharePoint has site administrators; who administers Ericsson Play is not stated.
- Six of the nine role names are inferred, and R4's goal is inferred entirely.

The questions this raised are in the Kickoff questions section.

### Use cases in the brief

Core covers the brief's three main issues (save storage, make content searchable, feed AI) plus the savings number the pitch requires. Next is asked for elsewhere in the challenge text. Stretch is optional, a higher level, or posed as an open question.

| ID | Use case | Main role | What happens | From the brief | Tier |
|------|------------------|---------|---------------------------------|--------------------------|--------|
| UC1 | Reduce a recording to text and slide frames | R1 | An administrator picks a recording. The tool produces a transcript and one image per slide shown, and reports the size before and after. | "replace content such as video with text and key frames" | Core |
| UC2 | Find duplicate files across systems | R1 | An administrator points the tool at several locations. It lists files that are the same, whatever their names. | "identify duplicates"; the sample files include copies with a suffix such as (1).pdf | Core |
| UC3 | Search for a subject | R3 | An employee types a subject. The tool returns the passages that match and the slide shown when they were said. | "A search for a subject returns the matching frame and text" | Core |
| UC4 | Provide the content to AI | R5 | The reduced content is available as clean text with its structure, in a form an AI agent or model can read. | "make content searchable and consumable by AI" | Core |
| UC5 | Report storage savings | R7, R9 | The tool shows bytes before and after, and the percentage saved, for each scenario it has run. | Pitch item 3: "Scenario-based percentage savings in data volume" | Core |
| UC6 | Clean up a leaver's files | R6 | The tool analyses a leaver's files, compares them with existing copies, and deletes only those that exist elsewhere. | "deleted only if a duplicate already exists" | Next |
| UC7 | Find slides shared between presentations | R1 | The tool splits presentations into slides, fingerprints each one, and shows which slides appear in more than one file. | "broken down into slides, with each slide given a hash as an identifier" | Next |
| UC8 | Follow a reduced recording | R3 | An employee opens a reduced recording and reads the transcript next to the slide that was on screen at each moment. | "Extracted text time-linked to the frame, so a phrase like 'as you see here' still makes sense" | Next |
| UC9 | Review and approve what gets removed | R1 | Before anything is deleted, the administrator sees what would go, what replaces it and why, and confirms. | Implied by "without losing information" and "How can duplicated data be identified and handled?" | Next |
| UC10 | Link a video frame to its source slide | R1, for R8 | A frame taken from a recording is recognised as slide N of document X and kept as a reference to it. | "identified by document number and slide number"; "linked to a single source of truth" | Stretch |
| UC11 | Handle revisions of a presentation | R1, for R8 | The tool recognises revisions of one presentation and shows which slides changed between them. | "several revisions, each with only minor changes to a slide" | Stretch |
| UC12 | Recreate a recording as a video | R3, inferred | From the transcript, frames and timings, the tool rebuilds a watchable version of the recording. | "can the recording be recreated as a video?" | Stretch |
| UC13 | Compress a file that must stay in its original form | R1 | A file that cannot be reduced to text and frames is compressed instead. | "The solution can include distilling data, compressing files" | Stretch |
| UC14 | Keep access after a duplicate is removed | R4 | When someone's copy is removed as a duplicate, they can still reach the copy that was kept. | Inferred: the brief does not say this | Stretch |

#### Output levels

The brief ranks what a reduced recording (UC1) can contain by "levels of complexity". Frame levels 3 and 5 are worded as alternatives to a screenshot, not additions to it.

| Output | Level | What the brief asks |
|------------------|--------------|--------------------------------------------------------------------|
| Text | 1 | Plain text |
| Text | 2 | Each speaker identified |
| Slide frame | 1 | A screenshot |
| Slide frame | 2 | A compressed screenshot |
| Slide frame | 3 | Identified by document number and slide number (this is UC10) |
| Slide frame | 4 | Identified and linked to a single source of truth (this is UC10) |
| Slide frame | 5 | Described in a text prompt so the slide can be recreated |
| Voice | None given | A voice sample. The brief does not say what it is for. |

### Coverage check: use cases

Every item in the brief's use-case list and every role is covered. Two use cases rest on inference, and three points are still open.

| Item in the brief | Where it went |
|-------------------------------------------------------|---------------------------------------------|
| Capture the text, plain or with speakers | UC1, text levels 1 and 2 |
| Capture a slide frame, levels 1 to 5 | UC1 frame levels; levels 3 and 4 are UC10 |
| Event compressed into text, an image, a slide identifier or a voice sample | UC1 and UC10; the voice sample is under output levels |
| Text time-linked to the frame | UC8 |
| Search returns the matching frame and text | UC3 |
| Recreate the recording as a video | UC12 |
| Identify and handle duplicated data | UC2, UC9 |
| Slides hashed so identical slides compare quickly | UC7 |
| Presentations with several revisions | UC11 |
| A leaver's files (challenge statement) | UC6 |
| Compressing files (challenge statement) | UC13 |
| Consumable by AI (challenge statement) | UC4 |
| Percentage savings (pitch item 3) | UC5 |

By role: R1 has seven use cases, R3 and R8 three each, and R5, R6 and R7 one each. R2 and R9 have none of their own: R2 is served by UC1 and UC8, and R9 by the pitch. R4 has only UC14.

#### Still open

- The brief says "certain types of video" become clean text. It does not say which recordings should not be reduced, which decides where UC1 stops and UC13 starts.
- The purpose of the voice sample is not stated.
- UC12 has no named beneficiary, and UC14 is not in the brief at all.

The first two are in the Kickoff questions section.
