# GAssetVault 개발 계획서

> **완료 여부:** 🟡 **부분 완료 (MVP · Phase 1~4 핵심 완료, REngine 실연동 및 Phase 5 고도화 예정)**
> **최종 업데이트:** 2026-12-19
> **후속 계획서:** [pack_storage_and_cache_plan.md](file:///d:/Works/Python/GAssetVault/docs/pack_storage_and_cache_plan.md) (완료), [ui_tray_and_local_storage_plan.md](file:///d:/Works/Python/GAssetVault/docs/ui_tray_and_local_storage_plan.md) (완료)

> **프로젝트 개요:** Unity, Unreal 및 커스텀 엔진(`REngine` 등)에서 사용할 대용량 게임 에셋을 **Google Drive(5TB)**에 체계적으로 보관하고, **로컬 통합 인덱스 + 표준화(GLB) 파이프라인 + HTTP API / MCP 서버**를 통해 사람과 AI가 즉시 검색·미리보기·임포트할 수 있는 **독립형(Standalone) 에셋 관리 시스템**

---

## 1. 배경 및 목표

### 1.1 해결하려는 문제
- 수많은 Unity/Unreal 에셋 팩(FBX, 텍스처, 사운드, 이펙트, 애니메이션 등)을 보유하고 있으나, 용량과 수량이 방대해 어떤 팩에 어떤 에셋이 있는지 파악하기 어려움.
- Windows와 Linux를 오가며 작업하거나, 직접 제작 중인 Rust Bevy 기반 AI 에디터(**`REngine`**, `D:\Works\Rust\REngine`)에서 AI가 레벨 디자인을 수행할 때 필요한 에셋을 즉시 찾아 프로젝트 폴더로 가져오는 자동화 파이프라인이 필요함.
- 특정 엔진에 종속되지 않고 `REngine`, `Unity`, `Unreal` 어디서든 재사용할 수 있어야 함.

### 1.2 핵심 목표
1. **독립형 백그라운드 서비스 (Standalone Asset Vault):** 특정 게임 엔진의 플러그인에 종속되지 않고, 로컬 HTTP API(`localhost:7878`)와 MCP 서버를 제공하는 독립 프로그램으로 구축.
2. **Google Drive 5TB 기반 On-Demand 아키텍처:** 원본 에셋은 Google Drive에 저장하고, 로컬에는 인덱스 DB(`SQLite`)와 썸네일만 유지해 0.01초 내외로 검색한 뒤 필요한 에셋만 `file_id`로 즉시 다운로드.
3. **표준 포맷(`GLB`) 및 물리 단위(`1m, Y-up`) 정규화:** 검색·웹 미리보기·AI 태깅·`REngine` 임포트는 단일 바이너리 `GLB(1m, Y-up)`로 통일하고, 호환성을 위해 원본 FBX 등도 함께 보존.
4. **AI 레벨 디자인 친화적 메타데이터:** Vision AI 태깅(멀티뷰 렌더링 + 바운딩 박스 비율 + 파일/폴더명)과 공간 메타데이터(`bounds_meters`, `pivot`, `placement_type`)를 함께 제공.

---

## 2. 핵심 설계 원칙

### 2.1 파일을 섞지 말고, 인덱스만 한곳에 모으기
- 에셋 팩 단위의 원본 폴더 구조와 텍스처·머티리얼 의존성을 임의로 뒤섞지 않음.
- **SHA-256 해시** 기반으로 중복 파일을 식별해 저장 용량과 인덱싱 비용을 절감.
- 낱개 텍스처 파일명 패턴(`_Albedo`, `_BaseColor`, `_Normal`, `_Roughness`, `_Metallic`, `_AO` 등)을 분석해 **PBR 머티리얼 번들**로 묶어 인덱싱.

### 2.2 저장 포맷 전략: `GLB` 기본 + `원본` 백업
- **기본 포맷 (`GLB`):** 메쉬, PBR 텍스처, 스켈레톤, 애니메이션이 단일 파일로 완결되며 Bevy(`REngine`) 네이티브 지원 및 웹 3D 뷰어(`Three.js`, `<model-viewer>`)와 완벽히 호환됨.
- **원본 보관 (`FBX` 등):** Google Drive 5TB 용량을 활용해 원본 FBX도 함께 보관. Unity Humanoid 리타게팅이나 Unreal 리깅 파이프라인 등 원본이 필요한 경우 선택적으로 꺼내 쓸 수 있도록 유지.

### 2.3 단위계 및 좌표계 정규화 (`1 unit = 1m, Y-up`)
| 대상 | 기본 단위 | 좌표계 | Vault 처리 방식 |
| :--- | :--- | :--- | :--- |
| **Vault 내부 표준 / `REngine` (Bevy)** | `1m` | Y-up (오른손) | 모든 3D 에셋을 `1m, Y-up` GLB로 정규화해 저장 및 제공 |
| **Unity** | `1m` | Y-up (왼손) | 정규화된 `1m` 단위 에셋 그대로 전달 (`1.0`배) |
| **Unreal** | `1cm` | Z-up (왼손) | 언리얼 출처 원본은 그대로 전달, `1m` 출처 에셋은 Import 시 `Uniform Scale = 100.0` 적용 |

- **휴리스틱 보정:** FBX 헤더의 `UnitScaleFactor`가 잘못 설정되어 소품/가구 등의 바운딩 박스가 비정상적으로 크게(예: 높이 30~500 이상) 잡히는 경우 `cm` 단위로 오인된 것으로 판단해 `0.01` 보정 또는 경고 플래그 기록.

### 2.4 AI 레벨 디자인을 위한 공간 메타데이터 & 태깅
- **공간 규격 저장:**
  - `bounds_meters`: `[width, height, depth]` (AI가 겹침 없이 간격 계산 및 타일링 수행)
  - `pivot`: `bottom_center`, `center` 등 (바닥 안착 기준점)
  - `placement_type`: `floor_tile`, `floor_prop`, `wall_mounted`, `ceiling` 등
- **Vision AI 자동 태깅:**
  - Blender Headless로 텍스처를 연결한 **멀티뷰 썸네일(예: 2×2 그리드)** 렌더링.
  - `[멀티뷰 썸네일 + 바운딩 박스 비율(Aspect Ratio) + 원본 파일/폴더 경로]`를 Vision AI에 함께 전달해 회색 메쉬 오인식(예: 냉장고 vs 캐비닛 vs 바닥 타일)을 최소화.

---

## 3. 시스템 아키텍처

```text
[원본 에셋 (.zip, .unitypackage, .uasset, .fbx, .glb, .png, .wav)]
        │
        ▼ (Ingestion & 정규화 파이프라인 - 1회성/배치)
  - 압축 해제 및 표준 포맷 추출 (.uasset은 Unreal Headless Export 활용)
  - Blender Headless: FBX → GLB 변환, 1m Y-up 정규화, 멀티뷰 썸네일 생성
  - AI 태깅 & 임베딩 생성
        │
        ├──▶ [Google Drive 5TB] (원본 + 변환된 GLB + DB/썸네일 백업)
        │         ▲
        │         │ (On-Demand: file_id 기반 필요한 파일만 다운로드)
        ▼         ▼
[Asset Vault 로컬 백엔드 (Python)]
  - SQLite (FTS5 + file_id + bounds_meters + pivot) + 로컬 벡터 DB
  - 로컬 다운로드 캐시 & 썸네일 저장소
  - FastAPI (HTTP API + 정적 웹 3D 뷰어) & FastMCP (AI 에이전트용 MCP 서버)
        │
        ├───────────────────┬───────────────────┐
        ▼                   ▼                   ▼
[REngine 어댑터]      [Unity 어댑터]      [Unreal 어댑터]
(Rust Bevy)          (C# Editor)         (Python / C++)
profile="bevy"       profile="unity"     profile="unreal"
```

---

## 4. 기술 스택 (Python 중심 크로스 플랫폼)

| 구성 요소 | 선정 기술 | 선정 이유 |
| :--- | :--- | :--- |
| **언어 / 런타임** | **Python 3.11+** | 3D/이미지/오디오 파싱, AI 태깅, Google Drive SDK, FastAPI/FastMCP 생태계가 가장 간결함 |
| **패키지 / 환경 관리** | **`uv`** | Windows와 Linux 양쪽에서 `uv sync` / `uv run`으로 동일한 실행 환경 보장 |
| **HTTP API / 웹 서빙** | **FastAPI** + `uvicorn` | 엔진 어댑터용 REST API 및 로컬 웹 3D 뷰어 정적 파일 서빙 |
| **MCP 서버** | **FastMCP** | Antigravity, Cursor 등 AI 에이전트에서 에셋 검색 및 프로젝트 폴더 복사 자동화 |
| **Google Drive 연동** | `google-api-python-client` | `file_id` 기반 메타데이터 동기화 및 On-Demand 다운로드 (대용량 배치는 필요 시 `rclone` 보조) |
| **DB / 검색** | **SQLite (FTS5)** + **`sqlite-vec`** (또는 `LanceDB`) | 별도 DB 서버 없이 단일 파일로 정확한 조건 필터링 + 의미 기반 벡터 검색 동시 지원 |
| **3D 처리 / 변환** | **Blender (Headless CLI)** + `trimesh` / `pygltflib` | FBX→GLB 변환, `1m` 정규화, 바운딩 박스 계산, 멀티뷰 썸네일 렌더링 |
| **언리얼 에셋 추출** | **Unreal Engine Headless (`UnrealEditor-Cmd.exe`)** | 공식 Python Export 스크립트로 `.uasset`을 `GLB/FBX`, `PNG`, `WAV`로 손실 없이 추출 (대안: `umodel`/`CUE4Parse` CLI) |
| **이미지 / 오디오 파싱** | `Pillow`, `mutagen` | 해상도·알파 채널 확인, 오디오 길이·샘플레이트 추출 |
| **웹 3D 뷰어 (선택)** | 정적 HTML + `<model-viewer>` 또는 `Three.js` | 별도 데스크톱 프레임워크 없이 Windows/Linux 브라우저에서 즉시 미리보기 |

---

## 5. 디렉터리 구조 및 데이터/API 초안

### 5.1 프로젝트 디렉터리 구조 (안)
```text
GAssetVault/
├── docs/
│   └── development_plan.md     # 개발 계획서
├── src/
│   └── gasset_vault/
│       ├── __init__.py
│       ├── config.py           # 경로, Google Drive, 포트(7878) 등 설정
│       ├── db/                 # SQLite 스키마, FTS5, 벡터 인덱스
│       ├── ingest/             # 압축 해제(.zip, .unitypackage), Blender/Unreal 변환기
│       ├── drive/              # Google Drive 인증, 업로드, file_id 기반 On-Demand 다운로드
│       ├── tagging/            # 멀티뷰 썸네일 생성, Vision AI 태깅, 임베딩
│       ├── api/                # FastAPI 서버 (/search, /import, /assets)
│       ├── mcp/                # FastMCP 서버 (search_assets, import_asset)
│       └── web/                # 로컬 웹 3D 뷰어 정적 파일
├── scripts/                    # Blender Headless / Unreal Export용 보조 스크립트
├── tests/
├── pyproject.toml
└── README.md
```

### 5.2 핵심 API & 엔진 연동 인터페이스 (초안)
- **`POST /search`**
  - 요청: `{ "query": "stone floor tile", "asset_type": "3d", "limit": 5 }`
  - 응답: `asset_id`, `name`, `tags`, `bounds_meters`, `pivot`, `placement_type`, `thumbnail_url`, `formats` 목록 반환 (로컬 SQLite에서 즉시 응답).
- **`POST /import`**
  - 요청: `{ "asset_id": "...", "target_dir": "D:/Works/Rust/REngine/assets/imported", "engine_profile": "bevy" }`
  - 동작: 로컬 캐시 확인 → 미보유 시 Google Drive `file_id`로 다운로드 → 프로파일에 맞는 포맷(`bevy`: `1m` GLB, `unity`: FBX+텍스처, `unreal`: FBX+텍스처 + 스케일 메타데이터)으로 타겟 폴더에 배치.
  - 응답: `{ "asset_path": "imported/stone_floor_01.glb", "bounds_meters": [2.0, 0.1, 2.0], "pivot": "bottom_center", "scale_hint": 1.0 }`

---

## 6. 단계별 개발 로드맵

### Phase 1: 프로젝트 초기화 & 로컬 인덱서 MVP — ✅ 완료
- [x] `uv` 호환 Python 프로젝트 세팅 (`pyproject.toml`, 기본 CLI 진입점; 현재 PC는 `.venv` + `pip`으로 설치)
- [x] SQLite DB 스키마 설계 및 구현 (`packs`, `assets`, `texture_bundles`, `assets_fts` FTS5 가상 테이블)
- [x] `.zip`, `.unitypackage`(tar.gz 경로 복원) 언패커 및 표준 포맷(`fbx`, `glb`, `gltf`, `obj`, `png`, `jpg`, `jpeg`, `tga`, `wav`, `ogg`, `mp3`) 필터링 스캐너 구현
- [x] SHA-256 중복 검사 및 PBR 텍스처 세트 자동 번들링 로직 구현

### Phase 2: 3D 변환·정규화 & 미디어 메타데이터 파이프라인 — 🟡 대부분 완료
- [x] Blender Headless 연동 스크립트 작성: FBX → GLB 변환 및 `1m, Y-up` 정규화 (Blender 5.3.1 팩 단위 `--batch` 검증 완료)
- [x] 바운딩 박스(`bounds_meters`), 피벗(`pivot`) 추출 및 `cm`/`m` 단위 오인 보정 휴리스틱 적용
- [ ] 텍스처 연결 멀티뷰(2×2) 썸네일 자동 렌더링 구현 *(현재 단일 뷰 3D 썸네일 + 누락 텍스처 재연결 완료, 2×2 멀티뷰는 고도화 예정)*
- [x] `Pillow`(이미지), `mutagen`(오디오) 메타데이터 추출기 연동

### Phase 3: Google Drive 5TB 연동 & On-Demand 캐시 — ✅ 완료
- [x] Google Drive OAuth 인증 및 폴더/파일 업로드 모듈 구현 (`DriveStorage` + `rclone` 백엔드)
- [x] DB 내 Google Drive `file_id` 매핑 및 인덱스 DB·썸네일 백업 동기화 (Storage Pack 46개 `file_id` 매핑 및 `index/vault.db` 업로드 완료)
- [x] 로컬 캐시 디렉터리 관리 및 `file_id` 기반 On-Demand 다운로드 구현 (격리 E2E 검증 완료)

### Phase 4: HTTP API + MCP 서버 & `REngine` 연동 — 🟡 대부분 완료
- [x] FastAPI 백엔드 구현 (`GET /health`, `POST /search`, `POST /import`, 썸네일/파일 서빙, 캐시 관리 API)
- [x] `engine_profile` (`bevy`, `unity`, `unreal`) 분기 처리 구현
- [x] MCP 서버 구현 (`mcp` 2.x `MCPServer`: `search_assets`, `get_asset_details`, `import_asset`, `list_packs`, `get_cache_status`, `pin_pack`)
- [ ] `REngine`(`D:\Works\Rust\REngine`) AI 에디터와 `http://127.0.0.1:7878` 실연동 테스트

### Phase 5: AI 자동 태깅, 웹 3D 뷰어 & 언리얼/유니티 확장 — ⬜ 예정 (웹 뷰어 1차 완료)
- [ ] Vision AI 기반 멀티뷰 썸네일 자동 태깅 및 설명 생성 파이프라인 구축
- [ ] 로컬 벡터 DB(`sqlite-vec` 또는 `LanceDB`) 연동으로 자연어 의미 검색 지원
- [x] 브라우저 기반 경량 웹 3D 뷰어(`<model-viewer>`) 1차 추가 *(캐시·설정 탭 및 트레이 확장은 [ui_tray_and_local_storage_plan.md](file:///d:/Works/Python/GAssetVault/docs/ui_tray_and_local_storage_plan.md)에서 진행)*
- [ ] Unreal Engine Headless(`.uasset` → `GLB/PNG/WAV` Export) 배치 스크립트 및 Unity/Unreal 얇은 어댑터 구현
