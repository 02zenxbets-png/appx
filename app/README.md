[![Deploy To Heroku](https://www.herokucdn.com/deploy/button.svg)](https://heroku.com/deploy?template=https://github.com/samsan174836-design/AD-Extrator/tree/main)

[![Deploy To Heroku](https://www.herokucdn.com/deploy/button.svg)](https://dashboard.heroku.com/new?template=https://github.com/gajendrajangid83/ApnaEx)

## Authorized YouTube download API

The Flask service exposes:

- `GET /api/youtube/info?url=<video-url>` for metadata and available quality caps.
- `GET /api/youtube/download?url=<video-url>&quality=best` to stream an MP4.
- `GET /health` for the service health check.

Set `YOUTUBE_API_KEY` and a comma-separated `YOUTUBE_ALLOWED_VIDEO_IDS` environment
variable before starting the service. Only explicitly allowlisted video IDs are accepted.
Send the key in the `X-API-Key` header. The downloader requires `yt-dlp` (installed
from `requirements.txt`) and FFmpeg on `PATH` for formats that need merging.

Example requests:

```bash
curl -H "X-API-Key: $YOUTUBE_API_KEY" \
  --get --data-urlencode "url=https://www.youtube.com/watch?v=VIDEO_ID" \
  http://localhost:5000/api/youtube/info

curl -H "X-API-Key: $YOUTUBE_API_KEY" \
  --get --data-urlencode "url=https://www.youtube.com/watch?v=VIDEO_ID" \
  --data-urlencode "quality=360p" \
  http://localhost:5000/api/youtube/download -o video.mp4
```

Quality values are the ones returned by `/info` (`best` or an available resolution).
YouTube may refuse metadata or media requests; the API reports those as errors and
does not try to bypass platform access restrictions.
                     
