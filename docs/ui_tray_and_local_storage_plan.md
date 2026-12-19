# GAssetVault 경량 UI · 시스템 트레이 · 로컬 HDD 저장소 개발 계획서

> **완료 여부:** ✅ **완료 (Phase 1~5 구현 및 `pytest 13/13` 검증 완료)**
> **최종 업데이트:** 2026-12-19
> **선행 문서:** [development_plan.md](file:///d:/Works/Python/GAssetVault/docs/development_plan.md) (부분 완료), [pack_storage_and_cache_plan.md](file:///d:/Works/Python/GAssetVault/docs/pack_storage_and_cache_plan.md) (완료)

> **문서 목적:** 터미널이나 환경변수 설정에 익숙하지 않은 일반 사용자도 손쉽게 `GAssetVault`를 사용할 수 있도록, **① 로컬 HDD/NAS 저장소 백엔드 지원**, **② 설정 영속화(`settings.json`) + 통합 웹 대시보드/설정 UI**, **③ 평소에는 시스템 트레이 아이콘으로 축소 상주하는 경량 런처(`gasset-vault tray`)**를 구현하기 위한 상세 개발 계획서.

---

## 1. 배경 및 설계 방향

### 1.1 해결하려는 문제
- 현재 `GAssetVault`는 CLI(`ingest`, `pack`, `cache`, `sync`)와 `.env` 환경변수 중심으로 구성되어 있어, 다른 사용자가 처음 세팅하거나 상태를 확인하기 어렵다.
- 저장소 백엔드가 Google Drive(`rclone`, `google_drive` API) 위주로 되어 있어, Google Drive를 쓰지 않고 **외장/내장 HDD, NAS, 네트워크 공유 폴더**에 ~100 MB Storage Pack을 두고 싶은 사용자를 지원하지 못한다.
- 에셋 서버를 상시 실행할 때 콘솔 창을 계속 띄워 둘 필요 없이 **시스템 트레이 아이콘**으로 조용히 축소되어 있어야 실사용 편의성이 높다.

### 1.2 아키텍처 선택: “경량 트레이 런처(`pystray`) + 로컬 웹 UI(`FastAPI`)”
| 방식 | 장점 | 단점 | 채택 여부 |
| :--- | :--- | :--- | :--- |
| **`pystray` 트레이 + 기존 FastAPI 웹 UI** | 추가 의존성 최소화(`pystray` 1개), 기존 `<model-viewer>` 3D 뷰어 재사용, Windows/Linux UI 일관성, 추후 Tauri/pywebview 래핑 용이 | 브라우저 탭을 통해 UI를 열게 됨 | **1차 기본 채택** |
| PyQt / PySide / Tkinter 네이티브 GUI | 단일 창 앱 형태 | 3D 뷰어 연동 복잡, OS별 유지보수·배포 용량 증가 | 비채택 |

- **Linux / 헤드리스 안전장치:** 일부 Linux 데스크톱 환경(Wayland 등)에서 트레이 아이콘 생성에 실패해도, 백그라운드 HTTP 서버는 중단되지 않고 정상 동작하도록 fallback 처리한다.

---

## 2. 목표 및 비목표

### 2.1 핵심 목표
1. **멀티 저장소 백엔드 지원:** `storage_backend`를 **`local`**(로컬 HDD/NAS 폴더), **`rclone`**(Google Drive 등), **`api`**(Google Drive OAuth API) 3종으로 통합 추상화한다.
2. **동일한 Pack + 캐시 전략 재사용:** `local` HDD/NAS를 저장소로 쓰더라도 ~100 MiB Storage Pack 구조와 빠른 SSD의 20~30개 로컬 캐시(`Weighted SLRU` + `Pin`)가 그대로 동작한다.
3. **설정 파일(`settings.json`) 영속화 및 API 제공:** 서버 재시작이나 `.env` 직접 편집 없이 웹 UI에서 저장소 종류/경로, 캐시 개수/용량, Blender/rclone 경로를 변경·검증·저장할 수 있다.
4. **통합 웹 UI (3탭):** 기존 `src/gasset_vault/web/index.html`을 **① 에셋 탐색**, **② 캐시 관리**, **③ 설정 및 정보** 3개 탭으로 확장한다.
5. **시스템 트레이 런처 (`gasset-vault tray`):** 트레이 아이콘으로 백그라운드 상주하며 메뉴 클릭 한 번으로 브라우저 UI, 설정, 캐시 상태 요약, 서버 재시작/종료를 제공한다.

### 2.2 비목표 (Non-Goals)
- PyQt/Electron 기반의 자체 설치형 인스톨러 제작 (추후 필요 시 Tauri/pywebview로 웹 UI 그대로 래핑).
- 다중 사용자 원격 인증/권한 시스템 (현재는 로컬 `127.0.0.1` 단일 사용자 도구 기준).

---

## 3. 시스템 구조

```mermaid
flowchart TD
    TRAY["시스템 트레이 런처\n(gasset-vault tray · pystray + Pillow)"]
    SRV["FastAPI 백그라운드 스레드\n(http://127.0.0.1:7878)"]
    WEB["통합 웹 UI (index.html)\n[에셋 탐색] [캐시 관리] [설정 및 정보]"]
    CFG["설정 영속화\n(data_dir/settings.json)"]
    CM["PackCacheManager\n(Tier 1: 20~30개 / Tier 2: 512MB)"]

    subgraph Backends["StorageClientProtocol (저장소 백엔드)"]
        LOCAL["LocalStorageClient\n(로컬 HDD / 외장 드라이브 / NAS)"]
        RCLONE["RcloneDriveClient\n(Google Drive via rclone)"]
        GAPI["DriveStorage\n(Google Drive OAuth API)"]
    end

    TRAY -->|"데몬 스레드 기동/종료"| SRV
    TRAY -->|"브라우저 열기 (#browse / #cache / #settings)"| WEB
    WEB <-->|"REST API"| SRV
    SRV <--> CFG
    SRV --> CM
    CM --> Backends
```

---

## 4. 세부 설계

### 4.1 로컬 HDD / NAS 저장소 백엔드 (`src/gasset_vault/drive/local.py`)
기존 `DriveClientProtocol` (`upload_file`, `download_file`)을 구현하는 **`LocalStorageClient`**를 추가한다.

- **설정 필드:**
  - `storage_backend: Literal["local", "rclone", "api"]` (기존 `drive_backend` 호환 유지 — `settings.json` 우선)
  - `local_storage_path: Path | None` (예: `E:\GameAssetArchive` 또는 `/mnt/nas/GAssetVault`)
- **동작 방식:**
  - 저장소 디렉터리 구조는 Google Drive와 완전히 동일하게 유지:
    ```text
    <local_storage_path>/
    ├── index/
    │   ├── vault.db
    │   └── vault.db.sha256
    ├── thumbnails/
    │   └── sp_thumbnails_XXXXXX.zip
    └── packs/
        ├── runtime/sp_runtime_XXXXXX.zip
        └── source/sp_source_XXXXXX.zip
    ```
  - `upload_file(local_path, name)`: `<local_storage_path>/<name>`으로 원자적 복사(`.tmp` → `os.replace`) 후 상대 경로(또는 `local:<rel_path>`) 반환.
  - `download_file(remote_ref, dest_path)`: `<local_storage_path>/<remote_ref>`에서 `dest_path`로 스트리밍 복사 (예외: 존재하지 않으면 명확한 `FileNotFoundError`).
  - `copy_directory(local_dir, remote_subdir)`: Storage Pack 일괄 복사.
  - `health_check()`: 경로 존재 여부, 읽기/쓰기 권한, 여유 공간(`shutil.disk_usage`) 반환.
- **사용 시나리오:**
  - 대용량 저속 HDD/NAS(`E:\Archive`)에 모든 100 MB Storage Pack 저장 + 빠른 NVMe SSD(`D:\Works\GAssetVaultData\cache\packs`)에 자주 쓰는 20~30개만 캐싱!
  - Google Drive 계정·OAuth·`rclone` 설정 없이도 **경로 하나만 지정**해 즉시 사용 가능.

### 4.2 설정 영속화 (`settings.json`) & 우선순위
1. **저장 위치:** `<data_dir>/settings.json` (기본값: `D:\Works\GAssetVaultData\settings.json` 또는 `~/.gasset_vault/settings.json`).
2. **로드 우선순위 (높은 순):**
   1. 명시적 환경변수 (`GASSET_VAULT_*`) — CI/테스트 및 헤드리스 오버라이드 보장
   2. `<data_dir>/settings.json` — 사용자가 UI에서 변경한 설정
   3. `.env` 파일 및 코드 기본값
3. **변경 가능 항목:**
   - 저장소 백엔드(`local` / `rclone` / `api`) 및 각 경로(`local_storage_path`, `rclone_remote`, `rclone_path`, `google_credentials_path`, `google_drive_root_folder_id`)
   - 캐시 설정(`cache_max_packs`, `cache_min_packs`, `cache_max_bytes`, `cache_policy`, `cache_half_life_days`, `prefetch_top_k`)
   - 패킹 설정(`pack_target_bytes`, `pack_tier_mode`)
   - 외부 도구 경로(`blender_path`, `unreal_editor_cmd`)
   - 서버 설정(`host`, `port` — 변경 시 재시작 필요 안내 표시)
4. **보안 고려:** API 응답 및 `settings.json`에 OAuth 시크릿 토큰 본문을 노출하지 않고 경로/설정 여부(`bool`)만 표시한다.

### 4.3 HTTP API 확장
| 엔드포인트 | 메서드 | 설명 |
| :--- | :--- | :--- |
| `/settings` | `GET` | 현재 적용된 설정 + 저장소 연결 상태 + 시스템 정보(디스크 여유 공간, 에셋/팩 수, Blender/rclone 감지 여부) 반환 |
| `/settings` | `PUT` | 설정 검증 후 `settings.json` 저장 및 런타임 `VaultConfig` / `PackCacheManager` 즉시 재바인딩 |
| `/settings/test-storage` | `POST` | 입력된 저장소(`local` 경로 또는 `rclone` 리모트)의 연결·권한·여유 공간 테스트 |
| `/storage-packs` | `GET` | *(기존 구현 완료)* 전체 Storage Pack 목록 조회 |
| `/cache/status` | `GET` | *(기존 구현 완료)* 캐시 팩 목록, 히트율, 사용량 조회 |
| `/cache/packs/{id}/pin` | `POST` / `DELETE` | *(기존 구현 완료)* 캐시 고정 / 해제 |
| `/sync/push` | `POST` | 현재 선택된 저장소 백엔드(`local` / `rclone` / `api`)로 Storage Pack 및 `vault.db` 백업/동기화 실행 (비동기 작업 상태 조회 가능) |

### 4.4 통합 웹 UI (`src/gasset_vault/web/index.html`) 확장
외부 프론트엔드 빌드 도구(Node/npm) 없이 **단일 정적 HTML/CSS/JS** 구조를 유지해 설치·배포를 단순화한다.

1. **탭 1: 에셋 탐색 (`#browse`)**
   - 키워드·타입(`3d`, `texture`, `audio`)·팩 필터 검색
   - 각 카드에 **캐시 상태 배지** (`Cached` 녹색 / `Remote ~45 MB` 회색) 표시
   - 우측 인스펙터: `<model-viewer>` 3D 미리보기, `bounds_meters`, `pivot`, `placement_type`, 소속 `Storage Pack` 및 **Pin 토글 버튼**, **원클릭 임포트(타겟 폴더 + `engine_profile` 선택)** 폼
2. **탭 2: 캐시 관리 (`#cache`)**
   - 상단 KPI 카드: **캐시 히트율(%)**, **캐시된 팩 수(`12 / 25`)**, **캐시 용량(`1.2 / 3.0 GiB`)**, **디스크 여유 공간**
   - 캐시된 Storage Pack 테이블: `pack_key`, `tier`, `segment`(`probation`/`protected`), `access_count`, `decayed_score`, `distinct_assets_hit`, **Pin/Unpin 토글**, 수동 **정리(`Evict`)**, **인기 팩 프리워밍(`Prewarm`)** 버튼
3. **탭 3: 설정 및 정보 (`#settings`)**
   - **저장소 선택:** `로컬 HDD / NAS` · `Google Drive (rclone)` · `Google Drive (OAuth API)` 라디오 선택에 따라 해당 입력 필드만 표시
   - **연결 테스트 버튼** (`POST /settings/test-storage`) 및 결과 배지
   - **캐시 정책 설정:** 최대 팩 수(기본 25), 최소 팩 수(기본 20), 최대 용량(GiB), 정책(`weighted_slru`/`lru`/`lfu`), 반감기(일)
   - **도구 경로 상태:** Blender / rclone 자동 감지 결과 표시 및 수동 지정 입력란
   - **시스템 정보:** 버전, `data_dir`, DB 크기, 총 에셋/팩 수, 현재 선택 저장소, `[저장소로 동기화]` 버튼

### 4.5 시스템 트레이 런처 (`src/gasset_vault/tray.py`)
- **의존성:** `pystray>=0.19.5` (optional extra `gui` 또는 기본 의존성 — `Pillow`는 이미 설치됨)
- **아이콘 생성:** 외부 `.ico` 파일 누락 방지를 위해 `Pillow`로 깔끔한 볼트(큐브/방패) 아이콘을 코드로 생성.
- **실행 흐름 (`gasset-vault tray`):**
  1. `uvicorn.Server`를 데몬 스레드로 기동 (`127.0.0.1:7878`).
  2. 이미 동일 포트가 사용 중이면 중복 실행 안내 후 브라우저만 열기 옵션 지원.
  3. 트레이 메뉴 구성:
     - `GAssetVault v0.1.0` (비활성 헤더)
     - `에셋 브라우저 열기` → `webbrowser.open("http://127.0.0.1:7878/#browse")`
     - `캐시 관리` → `webbrowser.open("http://127.0.0.1:7878/#cache")`
     - `설정 및 저장소` → `webbrowser.open("http://127.0.0.1:7878/#settings")`
     - `캐시: X/25 · 히트율 Y%` (주기적 상태 갱신 또는 클릭 시 새로고침)
     - `종료` → `uvicorn.Server.should_exit = True` 후 트레이 종료
  4. 트레이 초기화 실패 시(Linux Wayland/헤드리스 등) 경고 로그 출력 후 일반 HTTP 서버 포그라운드 모드로 자동 전환.
- **Windows 편의 실행:** 더블클릭용 `scripts/start_tray.vbs` 또는 `pythonw -m gasset_vault.cli tray` 안내(콘솔 창 숨김).

---

## 5. 모듈 변경 계획

```text
pyproject.toml                        # [수정] optional-dependencies 또는 dependencies에 pystray 추가
src/gasset_vault/
├── config.py                         # [수정] storage_backend, local_storage_path, settings.json 로드/저장
├── drive/
│   └── local.py                      # [신규] LocalStorageClient (로컬 HDD / NAS 백엔드)
├── cache/
│   └── manager.py                    # [수정] storage_backend == "local" 분기 및 런타임 설정 리로드 지원
├── api/
│   └── app.py                        # [수정] GET/PUT /settings, POST /settings/test-storage, POST /sync/push
├── web/
│   └── index.html                    # [수정] 3탭 UI (탐색 / 캐시 관리 / 설정 및 정보)
├── tray.py                           # [신규] pystray 기반 시스템 트레이 런처 (fallback 포함)
└── cli.py                            # [수정] tray 서브커맨드 및 local 백엔드 sync 지원
scripts/
└── start_tray.vbs                    # [신규] Windows 콘솔 창 없는 트레이 실행 스크립트 (선택)
tests/
└── test_local_storage_and_settings.py # [신규] LocalStorageClient, settings.json, API 테스트
```

---

## 6. 단계별 구현 로드맵

### Phase 1: `LocalStorageClient` & `settings.json` 영속화 — ✅ 완료
- [x] `src/gasset_vault/drive/local.py` 구현 (`upload_file`, `download_file`, `copy_directory`, `health_check`)
- [x] `VaultConfig`에 `storage_backend`, `local_storage_path`, `settings.json` 로드/저장 로직 추가
- [x] `PackCacheManager`가 `local` / `rclone` / `api` 3종 백엔드를 일관되게 선택하도록 통합
- **완료 기준:** Google Drive 없이 로컬 HDD 경로만으로 Storage Pack 업로드 → 격리 캐시 다운로드 → 추출 → 히트 테스트 통과

### Phase 2: 설정·저장소 테스트·동기화 HTTP API — ✅ 완료
- [x] `GET /settings`, `PUT /settings`, `POST /settings/test-storage`, `POST /sync/push` 구현
- [x] 런타임 설정 변경 시 `PackCacheManager` 상한값/백엔드 즉시 반영 및 시크릿 비노출 확인
- **완료 기준:** FastAPI `TestClient`로 설정 변경 → 영속화(`settings.json`) → 저장소 테스트 → 재조회 검증 통과

### Phase 3: 통합 웹 UI (탐색 / 캐시 관리 / 설정 및 정보) — ✅ 완료
- [x] `src/gasset_vault/web/index.html`에 3탭 레이아웃 추가
- [x] 에셋 카드 캐시 배지, 인스펙터 임포트 폼, 캐시 히트율/팩 목록 테이블(Pin/Evict/Prewarm), 저장소 선택 및 연결 테스트 UI 구현
- **완료 기준:** 브라우저(`http://127.0.0.1:7878`)에서 검색·캐시 관리·저장소 설정 변경이 오류 없이 동작

### Phase 4: 시스템 트레이 런처 (`gasset-vault tray`) — ✅ 완료
- [x] `pystray` 기반 `src/gasset_vault/tray.py` 구현 (`uvicorn` 데몬 스레드, 우클릭 메뉴, 상태 표시, 헤드리스 fallback)
- [x] `gasset-vault tray` CLI 명령 및 Windows 콘솔 숨김 실행 스크립트([start_tray.vbs](file:///d:/Works/Python/GAssetVault/scripts/start_tray.vbs)) 추가
- **완료 기준:** 트레이 실행 → 백그라운드 API 응답 → 메뉴에서 브라우저/설정 열기 → 트레이 종료 시 포트 해제 확인

### Phase 5: 테스트 & 문서화 — ✅ 완료
- [x] `tests/test_local_storage_and_settings.py` 추가 및 전체 `pytest` 13개 통과
- [x] `README.md` 및 본 문서의 완료 여부 업데이트

---

## 7. 검증 체크리스트
- [x] Google Drive 계정 없는 환경에서 `storage_backend = "local"` 경로만으로 전체 Pack 저장/검색/임포트 동작
- [x] 웹 UI에서 캐시 최대 팩 수(예: 25 → 20) 및 저장소 경로 변경 후 재시작해도 설정 유지
- [x] `gasset-vault tray` 실행 시 콘솔 없이도 트레이 아이콘으로 브라우저 열기·상태 확인·종료 가능 (`scripts/start_tray.vbs`)
- [x] Linux 등 트레이 미지원 환경에서 크래시 없이 HTTP 서버 포그라운드 모드로 fallback
- [x] 기존 `pytest` 10개 테스트 및 신규 3개 테스트 모두 통과 (`13 passed`)
