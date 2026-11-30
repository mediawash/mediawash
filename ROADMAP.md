# Roadmap

A roadmap, not a promise. Order and dates can change. Vote with a 👍 on the `platform-request` issues.

## File types

| Type | What crosses the cages | You get | Lost on purpose | When |
| --- | --- | --- | --- | --- |
| Images | Raw pixels | JPEG or PNG | EXIF, GPS, ICC, comments, animation | **v1** |
| PDF | Pages as images | Image PDF | Selectable text, links, forms, scripts, attachments | next |
| Video | Frames + PCM | MP4 (H.264 + AAC) | Extra tracks, subtitles, metadata | later |
| Audio | PCM samples | WAV, FLAC, AAC | Cover art, metadata | later |
| Office | Pages as images | Image PDF | Editing, macros, formulas | later |

## Where it runs

- **v1:** `docker compose` on your own machine or a Linux VM (Ubuntu 24.04 LTS, Debian 13).
- **Planned:** DigitalOcean and AWS, with disposable workers and quarantine and clean buckets in your own account.

## Connectors

Every connector wraps the same HTTP API. None of them opens the file. Ordered by how many developers use each stack
(Stack Overflow Developer Survey 2026; CMS share from W3Techs).

| Stage | Platforms |
| --- | --- |
| **v1** | Any HTTP stack (the API itself) · Node.js (Express, Next.js) · FastAPI · Django |
| **v1.1** | WordPress · ASP.NET Core · Flask · Laravel |
| **later** | S3 and DigitalOcean Spaces (with the cloud deployments) · Spring Boot · NestJS · Rails · Joomla and Drupal · Uppy · Terraform module |
