# Drive 중계 서버 (Cloudflare Worker)

학습 화면(GitHub Pages)에서 Google Drive 강의자료·교재·녹음을 **API 키 없이** 열기 위한 중계 서버입니다.
Drive는 다른 사이트의 브라우저가 파일을 바로 받는 것을 막지만, 서버가 받는 것은 막지 않습니다.

- 코드: `drive-proxy.js` (비밀값 없음)
- 이 앱 목록(`data/pdfs.json`, `data/lectures.json`)에 있는 Drive 파일만 중계합니다.
- 이 앱 사이트(`https://dacn3411-cpu.github.io`)에서 온 요청에만 응답합니다.
- 무료 요금제(하루 10만 요청)로 충분합니다.

## 배포 방법 1: GitHub 연결 (추천, 코드를 고치면 자동 반영)

1. https://dash.cloudflare.com 가입·로그인
2. **Workers & Pages** → **Create** → **Import a repository** → GitHub 연결 → `lecturerecord` 선택
3. 설정
   - Project name: `lr-drive`
   - **Root directory: `worker`** (`wrangler.toml` 이 있는 곳)
   - Deploy command: `npx wrangler deploy` (기본값)
4. 배포 후 Settings → Build → **Build watch paths** 의 Include 에 `worker/*` 를 넣습니다.
   봇이 15분마다 `main` 에 커밋하므로, 이걸 안 하면 매번 다시 배포됩니다.
5. 나온 주소(`https://lr-drive.<계정>.workers.dev`)를 `docs/js/drive-pdfs.js` 의 `DRIVE_PROXY_URL` 에 넣기

`worker/` 안의 파일이 `main` 에 올라가면 Cloudflare 가 자동으로 다시 배포합니다.
강의자료·녹음이 새로 생기는 것은 배포와 상관없이 바로 반영됩니다 (Worker 가 목록을 5분마다 새로 읽음).

## 배포 방법 2: 대시보드에서 붙여넣기 (자동 반영 안 됨)

1. https://dash.cloudflare.com 가입·로그인
2. 왼쪽 **Compute (Workers)** → **Workers & Pages** → **Create** → **Start with Hello World!**
3. 이름을 `lr-drive` 로 정하고 **Deploy**
4. **Edit code** → 기존 코드를 모두 지우고 `drive-proxy.js` 내용을 붙여넣기 → **Deploy**
5. 화면에 나온 주소(`https://lr-drive.<계정>.workers.dev`)를 `docs/js/drive-pdfs.js` 의 `DRIVE_PROXY_URL` 에 넣기

## 확인

`https://lr-drive.<계정>.workers.dev/file/<pdfs.json 에 있는 id>` 를 브라우저로 열면 파일이 받아집니다.
목록에 없는 id는 403, 주소 형식이 틀리면 404가 나옵니다.

## 코드를 고쳤을 때

방법 1은 자동 반영, 방법 2는 대시보드에 다시 붙여넣어야 반영됩니다. 테스트는 `tests/js/drive-proxy.test.mjs`.
