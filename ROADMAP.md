# Roadmap

A roadmap, not a promise. Order and dates can change. Vote with a 👍 on the `platform-request` issues.

Versions: the first public release is **0.1.0**, then 0.2.0 and so on. **1.0.0** comes when the API is stable and real
people use it.

## File types

| Type | What crosses the cages | You get | Lost on purpose | When |
| --- | --- | --- | --- | --- |
| Images | Raw pixels | JPEG or PNG | EXIF, GPS, ICC, comments, animation | **0.1.0** |
| PDF | Pages as images | Image PDF | Selectable text, links, forms, scripts, attachments | next |
| Video | Frames + PCM | MP4 (H.264 + AAC) | Extra tracks, subtitles, metadata | later |
| Audio | PCM samples | WAV, FLAC, AAC | Cover art, metadata | later |
| Office | Pages as images | Image PDF | Editing, macros, formulas | later |

## Where it runs

- **0.1.0:** `docker compose` on your own machine or a Linux VM running **Debian 13**, the first tested system. 1 GB of RAM
  minimum, plus a **lite mode** for 512 MB (smaller image size limit, one image at a time).
- **Next:** a DigitalOcean droplet. Ubuntu comes later, once it is tested.
- **Planned:** DigitalOcean and AWS, with disposable workers and quarantine and clean buckets in your own account.

## Connectors

Every connector wraps the same HTTP API. None of them opens the file. Ordered by how many developers use each stack
(Stack Overflow Developer Survey 2026; CMS share from W3Techs).

| Stage | Platforms |
| --- | --- |
| **0.1.0** | Any HTTP stack (the API itself) · Node.js (Express, Next.js) · FastAPI · Django |
| **0.2.0** | S3-compatible storage, **Cloudflare R2 first**, then AWS S3 and DigitalOcean Spaces · WordPress · ASP.NET Core · Flask · Laravel |
| **later** | Spring Boot · NestJS · Rails · Joomla and Drupal · Uppy · Terraform module |
