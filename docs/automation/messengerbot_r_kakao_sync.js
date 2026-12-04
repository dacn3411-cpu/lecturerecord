/**
 * LectureRecord AI — 카카오톡 단체 채팅방 주기적 백그라운드 수집 봇 (메신저봇R / MessengerBot R용)
 *
 * [동작 방식]
 * 1. 단톡방에 답장/알림을 보내지 않습니다. (완전 무음 백그라운드 수집)
 * 2. 지정한 단톡방(TARGET_ROOMS)의 메시지만 메모리/로컬 파일 버퍼에 조용히 모읍니다.
 * 3. 메시지가 오고 SEND_AFTER_QUIET_SECONDS(기본 60초) 동안 조용하면 모인 대화를 GitHub Actions로 업로드합니다.
 *    (연달아 오는 메시지는 한 번에 묶고, 전송 사이는 MIN_GAP_MINUTES 이상 띄웁니다. 30분마다 안전망 전송도 합니다.)
 * 4. GitHub Actions(sync_sources.py)가 문맥을 파악해 과제·시험·공지만 추출하고
 *    웹 태스크보드 · Notion · 삼성 캘린더에 자동 등록합니다. (채팅 원문은 Git 커밋에 남지 않습니다.)
 */

const CONFIG = {
  GITHUB_OWNER: "dacn3411-cpu",
  GITHUB_REPO: "lecturerecord",
  GITHUB_PAT: "YOUR_GITHUB_PAT_TOKEN", // Fine-grained PAT (Contents: Read/Write 또는 Actions/Metadata)

  // 수집할 단톡방 이름 키워드 목록 (비워두면 모든 단톡방 수집)
  TARGET_ROOMS: ["작치", "작업치료", "2학년", "3학년", "공지", "조별", "팀플", "ADL", "2분반", "동의병원", "근로복지공단", "실습"],

  // 새 메시지가 오고 이만큼(초) 조용하면 바로 전송 (연달아 오는 메시지는 한 번에 묶음). 0이면 사용 안 함
  SEND_AFTER_QUIET_SECONDS: 60,

  // 전송 사이 최소 간격 (분). GitHub 실행이 겹쳐 누락되지 않게 3분 이상 권장
  MIN_GAP_MINUTES: 3,

  // 안전망: 이 시간(분)마다는 무조건 한 번 확인해서 전송
  SYNC_INTERVAL_MINUTES: 30,

  // 발신자 실명 제거 (개인정보 보호)
  INCLUDE_SENDER: false,

  // 1회 전송 최대 문자 수 (GitHub repository_dispatch 64KB 제한 대응)
  MAX_PAYLOAD_CHARS: 42000,
};

const BUFFER_FILE = "/sdcard/lecturerecord_kakao_buffer.json";
let roomBuffers = loadBufferFromDisk();
let syncThread = null;
let isRunning = true;
let lastMessageAt = 0;
let lastFlushAt = 0;

function loadBufferFromDisk() {
  try {
    const raw = FileStream.read(BUFFER_FILE);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") return parsed;
    }
  } catch (e) {
    // ignore
  }
  return {};
}

function saveBufferToDisk() {
  try {
    FileStream.write(BUFFER_FILE, JSON.stringify(roomBuffers));
  } catch (e) {
    // ignore
  }
}

function isTargetRoom(room, isGroupChat) {
  if (!isGroupChat) return false;
  if (!CONFIG.TARGET_ROOMS || CONFIG.TARGET_ROOMS.length === 0) return true;
  const lower = String(room || "").toLowerCase();
  return CONFIG.TARGET_ROOMS.some((kw) => lower.indexOf(String(kw).toLowerCase()) !== -1);
}

function isIgnorableNoise(msg) {
  const s = String(msg || "").trim();
  if (s.length < 2) return true;
  const exactNoise = [
    "이모티콘을 보냈습니다.",
    "사진을 보냈습니다.",
    "동영상을 보냈습니다.",
    "삭제된 메시지입니다.",
  ];
  return exactNoise.indexOf(s) !== -1;
}

function formatNowKst() {
  const d = new Date();
  const pad = (n) => (n < 10 ? "0" + n : String(n));
  return (
    d.getFullYear() +
    "-" +
    pad(d.getMonth() + 1) +
    "-" +
    pad(d.getDate()) +
    " " +
    pad(d.getHours()) +
    ":" +
    pad(d.getMinutes())
  );
}

/**
 * 메신저봇R 메시지 수신 콜백 (단톡방에 답장하지 않고 버퍼에만 적재)
 */
function response(room, msg, sender, isGroupChat, replier, imageDB, packageName) {
  // 수신 확인용 로그: 메신저봇R 로그 화면에서 방 이름과 처리 결과를 볼 수 있습니다
  if (!isGroupChat) {
    Log.i("[LectureRecord] 건너뜀(개인톡): " + room);
    return;
  }
  if (!isTargetRoom(room, isGroupChat)) {
    Log.i("[LectureRecord] 건너뜀(TARGET_ROOMS에 없는 방): " + room);
    return;
  }
  if (isIgnorableNoise(msg)) {
    Log.i("[LectureRecord] 건너뜀(이모티콘/사진 등): " + room);
    return;
  }
  Log.i("[LectureRecord] 수집: " + room + " (" + String(msg).length + "자)");

  if (!roomBuffers[room]) {
    roomBuffers[room] = [];
  }

  const textLine = CONFIG.INCLUDE_SENDER ? sender + ": " + msg : String(msg);
  roomBuffers[room].push({
    time: formatNowKst(),
    text: textLine.slice(0, 1500),
  });

  // 방별 최근 150개 메시지만 유지
  if (roomBuffers[room].length > 150) {
    roomBuffers[room] = roomBuffers[room].slice(-150);
  }
  lastMessageAt = Date.now();
  saveBufferToDisk();
}

/**
 * 모인 채팅방 내용을 GitHub repository_dispatch (kakao_batch)로 일괄 업로드
 */
function flushBuffersToGitHub() {
  const roomNames = Object.keys(roomBuffers).filter(
    (r) => Array.isArray(roomBuffers[r]) && roomBuffers[r].length > 0
  );
  if (roomNames.length === 0) return;

  if (!CONFIG.GITHUB_PAT || CONFIG.GITHUB_PAT === "YOUR_GITHUB_PAT_TOKEN") {
    Log.e("[LectureRecord] GITHUB_PAT를 설정해주세요.");
    return;
  }

  const roomsPayload = [];
  let totalChars = 0;

  for (let i = 0; i < roomNames.length; i++) {
    const rName = roomNames[i];
    const msgs = roomBuffers[rName];
    const serializedLen = JSON.stringify(msgs).length;
    if (totalChars + serializedLen > CONFIG.MAX_PAYLOAD_CHARS && roomsPayload.length > 0) {
      break;
    }
    roomsPayload.push({
      room: rName,
      messages: msgs,
    });
    totalChars += serializedLen;
  }

  const body = JSON.stringify({
    event_type: "kakao_batch",
    client_payload: {
      rooms: roomsPayload,
      synced_at: formatNowKst(),
    },
  });

  const apiUrl =
    "https://api.github.com/repos/" +
    encodeURIComponent(CONFIG.GITHUB_OWNER) +
    "/" +
    encodeURIComponent(CONFIG.GITHUB_REPO) +
    "/dispatches";

  try {
    const conn = new java.net.URL(apiUrl).openConnection();
    conn.setRequestMethod("POST");
    conn.setDoOutput(true);
    conn.setConnectTimeout(15000);
    conn.setReadTimeout(15000);
    conn.setRequestProperty("Authorization", "Bearer " + CONFIG.GITHUB_PAT);
    conn.setRequestProperty("Accept", "application/vnd.github+json");
    conn.setRequestProperty("X-GitHub-Api-Version", "2022-11-28");
    conn.setRequestProperty("Content-Type", "application/json; charset=UTF-8");
    conn.setRequestProperty("User-Agent", "LectureRecord-MessengerBotR");

    const os = conn.getOutputStream();
    os.write(new java.lang.String(body).getBytes("UTF-8"));
    os.flush();
    os.close();

    const code = conn.getResponseCode();
    if (code >= 200 && code < 300) {
      // 전송 성공한 방만 버퍼 비우기
      for (let j = 0; j < roomsPayload.length; j++) {
        delete roomBuffers[roomsPayload[j].room];
      }
      saveBufferToDisk();
      Log.i("[LectureRecord] 카톡 배치 업로드 성공 (" + roomsPayload.length + "개 방)");
    } else {
      Log.e("[LectureRecord] 업로드 실패 HTTP " + code);
    }
  } catch (err) {
    Log.e("[LectureRecord] 전송 예외: " + err);
  }
}

function hasBufferedMessages() {
  return Object.keys(roomBuffers).some((r) => Array.isArray(roomBuffers[r]) && roomBuffers[r].length > 0);
}

function startBackgroundSyncLoop() {
  if (syncThread !== null) return;
  syncThread = new java.lang.Thread(
    new java.lang.Runnable({
      run: function () {
        while (isRunning) {
          try {
            java.lang.Thread.sleep(15 * 1000); // 15초마다 점검
            if (!isRunning) break;
            if (!hasBufferedMessages()) continue;

            const now = Date.now();
            const quietMs = CONFIG.SEND_AFTER_QUIET_SECONDS * 1000;
            const minGapMs = Math.max(1, CONFIG.MIN_GAP_MINUTES) * 60 * 1000;
            const safetyMs = Math.max(5, CONFIG.SYNC_INTERVAL_MINUTES) * 60 * 1000;

            const quietReady = quietMs > 0 && lastMessageAt > 0 && now - lastMessageAt >= quietMs;
            const gapOk = now - lastFlushAt >= minGapMs;
            const safetyDue = now - lastFlushAt >= safetyMs;

            if ((quietReady && gapOk) || safetyDue) {
              flushBuffersToGitHub();
              lastFlushAt = Date.now();
            }
          } catch (e) {
            if (!isRunning) break;
          }
        }
      },
    })
  );
  syncThread.start();
}

function onStart(activity) {
  isRunning = true;
  startBackgroundSyncLoop();
}

function onStop(activity) {
  isRunning = false;
  flushBuffersToGitHub();
  if (syncThread !== null) {
    syncThread.interrupt();
    syncThread = null;
  }
}

startBackgroundSyncLoop();
