<p align="center">
  <img src=".github/readme/banner.png" alt="ffdrive: free up storage, keep the knowledge" width="100%">
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-0B7A6B"></a>
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white">
  <img alt="Runs 100% locally" src="https://img.shields.io/badge/runs-100%25%20locally-0B7A6B">
</p>

<p align="center">
  <b>ffdrive shrinks big files like meeting recordings, keeps everything inside them,<br>and makes all of it searchable. Nothing leaves your computer.</b>
</p>

## ✨ What it does

<table>
  <tr>
    <td width="33%" valign="top" align="center">
      <h3>🎞️<br>Shrinks recordings</h3>
      Keeps every slide, word and voice. Drops the rest.
    </td>
    <td width="33%" valign="top" align="center">
      <h3>🔍<br>Search and ask</h3>
      Find any slide or sentence. Answers show their sources.
    </td>
    <td width="33%" valign="top" align="center">
      <h3>🧹<br>Safe clean-up</h3>
      Finds copies and old versions. A person approves every change.
    </td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%" valign="top" align="center">
      <img src=".github/readme/viewer.png" alt="A recording shown as its slides, with what was said next to each one"><br>
      <sub>Every slide, with what was said</sub>
    </td>
    <td width="50%" valign="top" align="center">
      <img src=".github/readme/compare.png" alt="Two versions of a slide side by side, with the changed words highlighted"><br>
      <sub>What changed between two versions, highlighted</sub>
    </td>
  </tr>
</table>

## 📊 In numbers

<table>
  <tr>
    <td width="25%" align="center"><h3>98%</h3><sub>smaller recording:<br>220 MB to 4.3 MB, voice kept</sub></td>
    <td width="25%" align="center"><h3>97%</h3><sub>less space on a 1.67 GB<br>folder of recordings and decks</sub></td>
    <td width="25%" align="center"><h3>2.4 s</h3><sub>to find a clip cut<br>from a longer recording</sub></td>
    <td width="25%" align="center"><h3>1,400+</h3><sub>automated tests,<br>Python and interface</sub></td>
  </tr>
</table>

<sub>Measured in our tests on real meeting recordings and slide decks, counting the space ffdrive's own files take.</sub>

## 🧠 AI only where it helps

A two-hour video has over 200,000 frames. Sending them all to a big AI model is slow, costly and hard to check. So ffdrive is mostly plain code that can be tested, with three video engines you choose in Settings:

<table>
  <tr>
    <td width="33%" valign="top"><b>⚡ Mint</b><br>The fastest: classic computer vision.</td>
    <td width="33%" valign="top"><b>🎯 Ginger</b><br>Matches what is said with what is on screen, and says so when nothing matches.</td>
    <td width="33%" valign="top"><b>🧠 Saffron</b><br>Asks a local AI model only when unsure, at most 12 times.</td>
  </tr>
</table>

<table>
  <tr>
    <td width="50%" valign="top">
      <h3>🛡️ Safe by design</h3>
      <ul>
        <li>ffdrive suggests; a person approves</li>
        <li>File owners hear about it first</li>
        <li>The only copy of a file is never deleted</li>
        <li>Removed files wait in a bin for 30 to 90 days</li>
      </ul>
    </td>
    <td width="50%" valign="top">
      <h3>🚧 Not done yet</h3>
      <ul>
        <li>No direct SharePoint or OneDrive link: it works on synced folders</li>
        <li>Speaker names only come from transcripts</li>
        <li>Tuned for English</li>
        <li>Slide accuracy on real recordings still to be measured</li>
      </ul>
    </td>
  </tr>
</table>

## 🧰 Built with

| | What it's for | Tools |
| :---: | :--- | :--- |
| 🎙️ | Speech to text | ![Whisper](https://img.shields.io/badge/Whisper-faster--whisper-444444) |
| 🎞️ | Video and pictures | ![FFmpeg](https://img.shields.io/badge/FFmpeg-007808?logo=ffmpeg&logoColor=white) ![OpenCV](https://img.shields.io/badge/OpenCV-5C3EE8?logo=opencv&logoColor=white) ![PySceneDetect](https://img.shields.io/badge/PySceneDetect-555555) |
| 📝 | Reading text in slides and pictures | ![Tesseract OCR](https://img.shields.io/badge/Tesseract-OCR-555555) |
| 📄 | Documents and decks | ![PyMuPDF](https://img.shields.io/badge/PyMuPDF-555555) ![LibreOffice](https://img.shields.io/badge/LibreOffice-18A303?logo=libreoffice&logoColor=white) ![python-pptx](https://img.shields.io/badge/python--pptx-555555) |
| 🔍 | Search by words and by meaning | ![OpenSearch](https://img.shields.io/badge/OpenSearch-005EB8?logo=opensearch&logoColor=white) ![EmbeddingGemma](https://img.shields.io/badge/EmbeddingGemma-4285F4) ![PyTorch](https://img.shields.io/badge/PyTorch-EE4C2C?logo=pytorch&logoColor=white) |
| 🤖 | Local AI for answers and hard cases | ![Ollama](https://img.shields.io/badge/Ollama-000000?logo=ollama&logoColor=white) ![Gemma](https://img.shields.io/badge/Gemma-4285F4) |
| 🗄️ | The catalogue of every file | ![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?logo=postgresql&logoColor=white) |
| 🌐 | The app | ![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white) ![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white) ![React](https://img.shields.io/badge/React-20232A?logo=react&logoColor=61DAFB) ![TypeScript](https://img.shields.io/badge/TypeScript-3178C6?logo=typescript&logoColor=white) ![Tailwind CSS](https://img.shields.io/badge/Tailwind_CSS-06B6D4?logo=tailwindcss&logoColor=white) ![Vite](https://img.shields.io/badge/Vite-646CFF?logo=vite&logoColor=white) |
| 📦 | Setup | ![Docker](https://img.shields.io/badge/Docker-2496ED?logo=docker&logoColor=white) ![uv](https://img.shields.io/badge/uv-DE5FE9?logo=uv&logoColor=white) |

Open-source tools and open AI models, all running locally, with our own code on top, written with help from the AI coding assistants Claude and Gemini.

---

<p align="center">
  <a href="GUIDE.md"><b>📖 Full guide</b></a> &nbsp;·&nbsp;
  <a href="GUIDE.md#setup"><b>🚀 Try it</b></a> &nbsp;·&nbsp;
  <a href="docs/architecture.md"><b>🏗️ How it's built</b></a> &nbsp;·&nbsp;
  <a href="LICENSE"><b>📄 MIT License</b></a>
</p>
