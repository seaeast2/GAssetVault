# GAssetVault 크기 기반 Pack 저장소 및 캐시 아키텍처 개발 계획서

> **완료 여부:** ✅ **완료 (Phase A~E 구현·마이그레이션·Drive 재업로드·격리 E2E 검증 완료; Phase F 선택 고도화 예정)**
> **최종 업데이트:** 2026-12-19
> **검증 요약:** Synty 75팩(61,713개 파일, 4.79 GiB) → **46개 Storage Pack (2.52 GiB)**, `pack verify 46/46 & 200/200 OK`, Drive 업로드 **14분 58초**, `pytest 10/10 passed`, 격리 On-Demand E2E 통과 (`Cache Miss` 19s 다운로드 + 12ms 추출 → `Cache Hit` 0ms)

> **문서 목적:** Google Drive API의 파일 생성 횟수 제한(`files.create` 초당 쓰기 제한)으로 인한 업로드 병목을 구조적으로 해결하고, **약 100 MB 크기 기반 불변(Immutable) Storage Pack** 단위 저장·다운로드·압축 해제 및 **20~30개 규모 지능형 로컬 캐시(Cache Hit / Frequency-Recency 전략)**를 구현하기 위한 상세 설계 및 개발 계획서.

> **관련 문서:** [development_plan.md](file:///d:/Works/Python/GAssetVault/docs/development_plan.md)

---

## 1. 배경 및 문제 정의

### 1.1 실측 결과 (Synty 75개 팩 기준)
현재 1차 MVP를 통해 `D:\Works\Unity\Warehouse\Synty`의 75개 패키지를 `D:\Works\GAssetVaultData`로 인제스트하고 개별 파일 단위로 Google Drive에 업로드한 실측 수치는 다음과 같다.

| 항목 | 실측 수치 |
| :--- | ---: |
| 원본 배포 팩 수 (`packs`) | 75개 |
| 인덱싱된 에셋 수 (`assets`) | 21,280개 (`3d` 19,347 / `texture` 1,932 / `audio` 1) |
| PBR 텍스처 번들 (`texture_bundles`) | 41개 |
| `vault.db` 크기 | 31.15 MB |
| `vault/` (압축 해제된 원본 FBX·PNG·WAV 등) | 2,360.56 MB |
| `cache/glb/` (변환된 `1m Y-up` GLB 19,250개) | 1,904.32 MB |
| `thumbnails/` (썸네일 21,182개) | 494.68 MB |
| Google Drive 개별 업로드 파일 수 | 약 61,713개 (총 4.678 GiB) |
| Google Drive `rclone copy` 소요 시간 (`--tpslimit 10`) | **6시간 2분 18초** |

### 1.2 근본 원인
- Google Drive API는 미디어 업로드용 Batch 엔드포인트를 지원하지 않는다.
- 파일 크기가 10 KB든 100 MB든 파일 1개 생성(`files.create`)마다 메타데이터·업로드 세션 트랜잭션이 발생하며, 계정당 초당 쓰기 제한이 강하게 적용된다.
- 반대로 대역폭 자체는 충분하므로 **100 MB 내외의 단일 아카이브 파일**은 고속 통신망 환경에서 수 초 내에 업로드·다운로드가 가능하다.
- 또한 게임 에셋 라이브러리는 한 번 적재되면 수정되지 않고 반복 조회·다운로드만 일어나는 **Write-Once, Read-Many(불변 라이브러리)** 특성이 강하다.

### 1.3 용어 정의 (기존 개념과의 혼선 방지)
| 용어 | 대응 테이블 | 설명 |
| :--- | :--- | :--- |
| **Source Pack** | `packs` (기존) | 제작자/스토어 배포 단위 (예: `POLYGON_Dungeon_Unity_2020_3_v1_9_4`, `Kitchen_Pack`) |
| **Storage Pack** | `storage_packs` (신규) | Google Drive 저장·전송·캐싱을 위해 **약 100 MB 크기 기준으로 묶은 불변 압축 볼륨** (예: `sp_runtime_000012.zip`) |
| **Tier** | `storage_packs.tier` | 용도별 분리 저장 계층 (`runtime`, `source`, `thumbnails`, `mixed`) |
| **Cache Entry** | `pack_cache_state` (신규) | 로컬 디스크에 다운로드되어 유지 중인 Storage Pack의 상태·접근 통계·고정(Pin) 정보 |

---

## 2. 목표 및 비목표

### 2.1 핵심 목표
1. **크기 기반 불변 Storage Pack (~100 MB):** 파일 개수가 아닌 압축 파일 크기(목표 **100 MiB**) 단위로 에셋을 묶어 Google Drive 파일 수를 약 6만+ 개 → **약 50개 내외(약 1,200배 감소)**로 축소한다.
2. **메타데이터·썸네일 100% 로컬 즉시 응답:** 외부 프로젝트(`REngine`, `Unity`, `Unreal`, MCP 에이전트)가 검색하거나 상세 정보를 요청할 때 Google Drive 호출 없이 로컬 DB(`vault.db`), 썸네일(`thumbnails/`), `description`, `tags`, `bounds_meters`, 캐시 상태(`is_cached`)를 즉시 반환한다.
3. **요청 기반 투명 다운로드 및 추출:** 외부 프로젝트가 특정 에셋을 요청(`POST /import`, MCP `import_asset`)하면, GAssetVault가 해당 에셋이 속한 Storage Pack을 확인 → 로컬 캐시 미보유 시 다운로드 → 압축 해제/필요 리소스 추출 → 대상 프로젝트 폴더로 전달(PBR 텍스처 번들 등 의존성 포함)한다.
4. **지능형 20~30개 Pack 캐시 유지:** 로컬에 약 **20~30개의 Storage Pack**(기본값 25개, 약 2.5~3.0 GiB 상한)을 유지하며, 단순 선입선출이 아닌 **빈도 + 최근성 + 지역성 + 고정(Pin)** 기반 캐시 히트/교체 전략을 통해 자주 사용하는 에셋과 팩을 기억한다.
5. **무결성·동시성·이식성 보장:** SHA-256 검증, Zip Slip 방어, Single-Flight 중복 다운로드 방지, Windows/Linux 동일 경로 규격(POSIX 상대경로)을 유지한다.

### 2.2 비목표 (Non-Goals)
- Google Drive 웹 UI에서 개별 `.fbx`/`.glb` 파일을 직접 탐색·열람하는 기능.
- 봉인(Sealed)된 기존 Storage Pack 내부 파일을 제자리에서 수정/삭제하는 기능 (새 버전은 Append-Only 방식으로 신규 Pack에 기록).
- 원격(Google Drive) 무결성 검증 완료 전 로컬 원본 파일을 자동 삭제하는 동작.

---

## 3. 시스템 아키텍처 및 데이터 흐름

### 3.1 전체 구성도

```mermaid
flowchart LR
    subgraph Clients["외부 클라이언트 / AI 에이전트"]
        RE["REngine (Rust Bevy)"]
        UN["Unity / Unreal 어댑터"]
        MCP["MCP 에이전트 (Antigravity/Cursor)"]
        WEB["로컬 웹 3D 뷰어"]
    end

    subgraph Vault["GAssetVault (독립 로컬 서비스 :7878)"]
        API["FastAPI / MCP Server"]
        DB["로컬 SQLite (vault.db)\nFTS5 + metadata + description\n+ storage_packs + access telemetry"]
        THUMBS["로컬 썸네일 저장소\n(thumbnails/ 상시 보관)"]
        SVC["Import Service\n(engine_profile 분기)"]
        CACHE["PackCacheManager\n(20~30개 캐시, SLRU+LFU-Decay, Pin)"]
        EXT["Archive Extractor\n(단일 엔트리 / PBR 의존성 추출)"]
        ECACHE["Extracted Micro-Cache\n(최근 추출 에셋 소량 보관, 선택)"]
    end

    subgraph Cloud["Google Drive 5TB (불변 라이브러리)"]
        IDX["index/vault.db"]
        TZIP["thumbnails/thumbnails_0001.zip ..."]
        RPACKS["packs/runtime/sp_runtime_XXXX.zip (~100MB)"]
        SPACKS["packs/source/sp_source_XXXX.zip (~100MB)"]
    end

    RE & UN & MCP & WEB --> API
    API --> DB
    API --> THUMBS
    API --> SVC
    SVC --> CACHE
    CACHE --> EXT
    EXT --> ECACHE
    CACHE <-->|"Cache Miss 시에만 100MB 단위 다운로드"| RPACKS & SPACKS
    DB -.->|"인덱스 백업/동기화"| IDX
    THUMBS -.->|"초기 1회 동기화"| TZIP
```

### 3.2 검색 vs 임포트 시퀀스

```mermaid
sequenceDiagram
    participant C as 외부 프로젝트 / AI
    participant V as GAssetVault (API/MCP)
    participant DB as SQLite + Thumbnails
    participant CM as PackCacheManager
    participant GD as Google Drive

    Note over C,DB: 1) 검색 및 탐색 (네트워크 I/O 0회)
    C->>V: POST /search { query: "stone floor tile" }
    V->>DB: FTS5 검색 + storage_packs / pack_cache_state JOIN
    DB-->>V: 메타데이터, description, tags, thumbnail_url, is_cached
    V-->>C: 즉시 응답 (< 50ms)

    Note over C,GD: 2) 에셋 요청 / Import (캐시 히트 또는 100MB Pack 다운로드)
    C->>V: POST /import { asset_id, target_dir, engine_profile: "bevy" }
    V->>DB: asset_pack_entries 조회 (variant="glb")
    DB-->>V: storage_pack_id, entry_path, sha256, drive_file_id
    V->>CM: ensure_pack_cached(storage_pack_id)
    alt Cache Hit (로컬 20~30개 캐시 내 존재)
        CM->>CM: hit 통계 갱신 (access_count++, decayed_score 갱신)
        CM-->>V: local_zip_path (cache_hit=true)
    else Cache Miss (로컬 미보유)
        CM->>CM: Single-Flight Lock 획득
        CM->>GD: storage_pack 단일 파일 (~100MB) 다운로드 (.part)
        GD-->>CM: 바이너리 스트림
        CM->>CM: SHA-256 무결성 검증 & os.replace() 원자적 이동
        CM->>CM: 캐시 상한 초과 시 교체(Eviction) 수행
        CM-->>V: local_zip_path (cache_hit=false)
    end
    V->>V: zip에서 entry_path (+ 의존 텍스처) 안전 추출
    V->>V: target_dir로 복사 & scale_hint 계산
    V->>DB: asset_access_log 기록
    V-->>C: { exported_file, cache_hit, download_ms, extract_ms, bounds_meters }
```

---

## 4. Storage Pack (~100 MB 불변 볼륨) 설계

### 4.1 아카이브 포맷 선정
| 후보 포맷 | 장점 | 단점 | 채택 여부 |
| :--- | :--- | :--- | :--- |
| **혼합 압축 `.zip` (ZIP64)** | Python 표준 `zipfile` 내장(추가 바이너리 불필요), 단일 멤버 랜덤 액세스(`zf.open(entry)`) 지원, Windows/Linux 호환, 향후 비압축 멤버 대상 HTTP `Range` 부분 다운로드 확장 가능 | `zstd` 대비 텍스트/메쉬 압축률 소폭 열세 | **1차 기본 채택** |
| `.tar.zst` | 압축률과 해제 속도 우수 | 단일 에셋 추출 시 앞부분 스트림을 순차 스캔해야 해 랜덤 액세스가 느림 | 2차 옵션으로 보류 |
| 분할 압축 `.zip.001` | 정확히 100 MB로 절단 가능 | 단일 에셋을 꺼내려면 분할 볼륨 여러 개가 모두 필요해 캐시 효율 저하 | **비채택** |

**ZIP 혼합 압축 규칙:**
- 이미 압축된 확장자(`.png`, `.jpg`, `.jpeg`, `.webp`, `.ogg`, `.mp3`, `.zip`, `.glb` 내 JPEG/PNG/Draco): **`ZIP_STORED` (무압축 저장)** — CPU 낭비 방지 및 압축·해제 속도 극대화.
- 압축 효율이 높은 확장자(`.fbx`, `.obj`, `.gltf`, `.wav`, `.tga`, `.json`): **`ZIP_DEFLATED` (`compresslevel=6`)** — 용량 절감.
- `.glb`는 모델 버텍스 데이터 비중과 텍스처 비중이 섞여 있으므로, 실측 기준 압축률 10% 미만이면 `ZIP_STORED`로 자동 전환하는 옵션을 둔다.

### 4.2 티어(Tier) 분리 vs 통합 패킹 비교
| 모드 | 구조 | 장점 | 단점 |
| :--- | :--- | :--- | :--- |
| **`tier` 분리 (권장 기본값)** | `runtime`(`glb`·경량 `audio`·필수 `texture`), `source`(`fbx`·원본 `obj`·원본 대용량 `texture`), `thumbnails` 분리 | `REngine`(`bevy`)이 GLB만 찾을 때 원본 FBX를 같이 내려받지 않아 **동일 캐시 용량(2.5~3 GB)으로 약 2배 많은 에셋을 캐시** | 팩 메타데이터 관리 티어 필드 추가 필요 |
| `mixed` 통합 | 동일 Source Pack의 GLB와 FBX를 같은 Storage Pack에 수록 | Unity와 Bevy를 동시에 쓰는 단일 프로젝트에서는 팩 수 감소 | Bevy 전용 작업 시 캐시 공간의 약 50% 이상이 미사용 FBX로 점유됨 |

- `VaultConfig.pack_tier_mode: Literal["split", "mixed"] = "split"` 설정으로 두 모드를 모두 지원하며, 기본값은 **`split`**으로 한다.
- **`thumbnails` 아카이브:** 21,182개 썸네일(~495 MB)은 `thumbnails_0001.zip` ~ `thumbnails_0005.zip` (~100 MB 단위)으로 Google Drive에 보관하고, 로컬 PC에는 **항상 압축 해제된 상태**로 두어 검색·웹 UI가 지연 없이 즉시 표시한다.

### 4.3 크기 기반 분할 및 지역성(Locality) 보존 알고리즘
무작위 파일 패킹을 하면 같은 레벨에 쓰이는 에셋들이 여러 100 MB 팩에 흩어져 **캐시 증폭(Cache Amplification)**이 발생한다. 따라서 **크기 기준(100 MiB) 분할 + Source Pack/폴더 지역성 보존 정렬**을 함께 적용한다.

1. **파라미터:**
   - `pack_target_bytes = 100 * 1024 * 1024` (100 MiB)
   - `pack_hard_max_bytes = 120 * 1024 * 1024` (120 MiB)
2. **정렬 순서 (지역성 극대화):**
   - `(tier, source_pack_name, relative_dir, asset_type, name, sha256)` 순으로 정렬.
   - 예: `POLYGON_Dungeon`의 바닥/벽/소품이 연속된 Storage Pack 1~2개 안에 함께 들어가므로, 던전 레벨을 꾸밀 때 **1개 팩만 받아도 수백 개 관련 에셋이 연속 캐시 히트**된다.
3. **패킹 규칙 (Greedy Sequential Bin-Packing):**
   - 현재 버퍼 `current_pack`의 예상 압축 후 크기가 `pack_target_bytes`를 초과하면 현재 팩을 **봉인(`sealed`)**하고 새 팩을 연다.
   - 단, 직전 엔트리를 넣었을 때 `pack_hard_max_bytes`를 넘지 않는 경우에만 추가하고, 넘으면 먼저 봉인한다.
   - **대형 단일 파일 예외:** 파일 1개 크기가 이미 `pack_target_bytes`를 넘는 경우(`> 100 MiB`), 분할하지 않고 전용 Storage Pack(`is_oversized = 1`) 1개에 단독 수록한다.
   - **중복 제거(Content-Addressed Deduplication):** `sha256`이 동일한 파일은 Storage Pack에 1번만 저장하고, `asset_pack_entries`에서 여러 `asset_id`가 같은 `(storage_pack_id, entry_path)`를 참조하도록 매핑한다.
   - **PBR 텍스처 번들 지역성:** 같은 `texture_bundles`에 속한 텍스처 맵(`_Albedo`, `_Normal`, `_Roughness`, `_Metallic`, `_AO`)은 가능하면 분할 경계에 걸치지 않도록 같은 Storage Pack에 묶는다.

### 4.4 불변성(Immutability) 및 내부 구조
- **파일명 규칙:** `sp_{tier}_{seq:06d}_{sha256_8}.zip`
  - 예: `sp_runtime_000012_a3f9c01b.zip`
  - 해시 접두어를 포함해 파일명만으로도 동일 버전 여부를 판별하고, CDN/캐시 충돌을 원천 차단한다.
- **아카이브 내부 구조:**
  ```text
  sp_runtime_000012_a3f9c01b.zip
  ├── manifest.json                 # Storage Pack 메타데이터 (버전, sha256, 엔트리 목록)
  └── objects/
      ├── glb/
      │   └── 74411b69-f169-5327-8fa5-a57d906a0bef.glb
      └── orig/
          └── <sha256_prefix>/<asset_id>.<ext>
  ```
- **`manifest.json` 스키마:**
  ```json
  {
    "schema_version": 1,
    "pack_key": "sp_runtime_000012_a3f9c01b",
    "tier": "runtime",
    "created_at": "2026-12-19T08:00:00Z",
    "source_packs": ["POLYGON_Dungeon_Unity_2020_3_v1_9_4"],
    "file_count": 412,
    "entries": [
      {
        "asset_id": "74411b69-f169-5327-8fa5-a57d906a0bef",
        "variant": "glb",
        "entry_path": "objects/glb/74411b69-f169-5327-8fa5-a57d906a0bef.glb",
        "sha256": "...",
        "uncompressed_size": 124560
      }
    ]
  }
  ```
  - `manifest.json`을 아카이브 내부에 포함시키면 향후 `vault.db`가 손상되어도 아카이브만으로 인덱스를 부분 복구할 수 있다.

### 4.5 증분(Incremental) 추가 정책
- 새 에셋 팩을 인제스트할 때는 이미 `sealed`/`uploaded` 상태인 Storage Pack을 **절대 수정하지 않는다.**
- 신규 에셋은 별도의 `building` 버퍼에 모았다가 목표 크기(100 MiB) 도달 시 또는 사용자가 `pack build --flush`를 실행할 때 새 Storage Pack으로 봉인·업로드한다.

---

## 5. 로컬 캐시 및 히트/교체(Eviction) 전략 상세 설계

### 5.1 3계층 로컬 저장 구조
| 계층 | 경로 | 기본 상한 | 교체 대상 | 역할 |
| :--- | :--- | :--- | :--- | :--- |
| **Tier 0 (상주 메타데이터)** | `vault.db`, `thumbnails/` | 무제한 (~530 MB) | 아니오 (영구) | 검색, `description`, `tags`, 썸네일, 임베딩 즉시 제공 |
| **Tier 1 (Storage Pack 캐시)** | `cache/packs/*.zip` | **25개 (20~30개 목표) / 3.0 GiB** | 예 (지능형 교체) | 다운로드된 ~100 MB Storage Pack 보관 |
| **Tier 2 (추출 마이크로 캐시)** | `cache/extracted/` | 512 MiB (LRU) | 예 (단순 LRU) | 최근 반복 요청된 개별 `.glb`/`.fbx` 파일 즉시 복사 (압축 해제 비용 0) |

### 5.2 캐시 히트 전략: SLRU + 시간 감쇠 가중 점수(Frequency-Recency Hybrid)
단순 `LRU`는 일회성 탐색(예: 25개 팩을 한 번씩 훑어보는 작업)으로 자주 쓰는 핵심 팩이 전부 밀려나는 **캐시 오염(Scan Pollution)**에 취약하다. 반대로 단순 `LFU`는 과거에 한 번 몰아서 썼던 팩이 영원히 자리를 차지하는 문제가 있다.

이를 해결하기 위해 **2-세그먼트 SLRU(Probation / Protected) + 시간 감쇠 가중 점수(Weighted LFU-Decay)**를 결합한 정책을 기본 채택한다.

#### (1) 2-세그먼트 구조 (기본 25개 캐시 기준)
- **`Probation` 영역 (기본 10개):** 새로 다운로드된 Storage Pack이 최초 진입하는 구역. 1회성 탐색 팩이 여기서 바로 교체되도록 하여 핵심 팩을 보호한다.
- **`Protected` 영역 (기본 15개):** 서로 다른 시간대 또는 **2회 이상 히트(`access_count >= 2`)**했거나 **2종류 이상의 에셋이 사용(`distinct_assets_hit >= 2`)**된 팩이 승격되는 구역.
- **`Pinned` 집합 (상한 제외 또는 별도 관리):** 사용자나 특정 프로젝트가 명시적으로 고정(`is_pinned = 1`)한 팩은 자동 교체 대상에서 제외한다.

#### (2) 시간 감쇠 가중 점수 (Eviction Priority Score)
각 교체 후보 팩 `p`의 유지 점수 `S(p)`는 다음과 같이 계산하고, **점수가 가장 낮은 팩부터 제거**한다.

$$
S(p) = \left( w_f \cdot \ln(1 + F_d(p)) + w_a \cdot \ln(1 + D(p)) \right) \cdot e^{-\lambda \cdot \Delta t}
$$

- `F_d(p)`: 시간 감쇠가 적용된 누적 히트 횟수 (이전 접근에서 갱신 시 `F_d ← F_d · exp(-λ · Δt_prev) + 1.0`)
- `D(p)`: 해당 팩 내에서 **서로 다른 에셋이 몇 종류 사용되었는지**(`distinct_assets_hit`) — 단일 에셋 1개만 반복 호출된 팩보다, 레벨 전체에 여러 에셋이 두루 쓰이는 핵심 팩을 우대
- `Δt`: 마지막 접근 이후 경과 일수 (`last_accessed_at` 기준)
- `λ = ln(2) / half_life_days` (기본 `half_life_days = 14`일)
- 기본 가중치: `w_f = 0.6`, `w_a = 0.4`

> **운영 팁:** 모든 파라미터(`cache_max_packs`, `cache_min_packs`, `cache_max_bytes`, `cache_half_life_days`, `cache_policy`)는 `VaultConfig`에서 설정 가능하도록 설계하고, 비교 테스트를 위해 `policy = "lru" | "lfu" | "weighted_slru"`를 스위칭할 수 있게 한다.

### 5.3 교체(Eviction) 트리거 및 안전 규칙
1. **트리거 조건 (하나라도 충족 시 실행):**
   - `cached_pack_count > cache_max_packs` (기본 25개)
   - `total_cached_bytes > cache_max_bytes` (기본 3.0 GiB)
   - `disk_free_bytes < min_free_disk_bytes` (기본 5.0 GiB)
2. **목표 수량 (히스테리시스):**
   - 25개 초과 시 한 번에 1개만 지우지 않고 `cache_min_packs` (또는 `cache_max_packs - 2`) 및 `cache_max_bytes * 0.90` 이하가 될 때까지 정리하여 불필요한 반복 삭제를 줄인다.
3. **절대 교체 금지 조건:**
   - `is_pinned = 1` 인 팩
   - 현재 다운로드/추출 작업이 진행 중인(`in_flight_ref_count > 0`) 팩
   - 디스크 부족(`min_free_disk_bytes`)으로 비-핀 팩을 모두 지웠는데도 공간이 부족한 경우, 핀 팩을 임의로 지우지 않고 명확한 `InsufficientCacheSpaceError`를 반환한다.

### 5.4 자주 쓰는 에셋 기억 및 선제적 프리워밍(Prewarm)
- **프로젝트별 사용 컨텍스트 기록:** `POST /import` 요청에 선택적 `project_id`(예: `"REngine:dungeon_level"`)를 받아 `asset_access_log`에 저장한다.
- **기동 시 프리워밍 (`prefetch_top_k`):** 서비스 시작 시 `cache_max_packs` 범위 내에서 `decayed_score` 상위 `K`개 팩 중 로컬에 없는 팩을 백그라운드에서 조용히 다운로드하는 옵션(기본값 `0`, 설정 시 활성).
- **검색 응답에 캐시 상태 노출:** `POST /search`가 `is_cached`, `pack_size_bytes`, `estimated_download_bytes`, `access_count`를 함께 반환하므로, AI나 UI가 이미 로컬에 있는 에셋을 우선 추천하거나 다운로드 소요를 예측할 수 있다.

### 5.5 동시성 및 장애 복구
- **Single-Flight 다운로드:** AI 레벨 디자인이 동시에 10개 프롭을 요청하고 모두 같은 Storage Pack에 속해 있을 때, 팩별 `threading.Lock`으로 **Google Drive 다운로드를 단 1회만 수행**하고 나머지 9개 요청은 완료 후 즉시 캐시 히트로 추출한다.
- **원자적 저장(Atomic Commit):** `cache/packs/.downloading/{pack_key}.part`에 내려받고, `sha256` 검증 통과 후 `os.replace()`로 `cache/packs/{pack_key}.zip`으로 이동한다.
- **손상 자동 복구:** 캐시된 `.zip`이 `BadZipFile`이거나 `sha256` 검증에 실패하면 해당 캐시 파일을 즉시 제거하고 **최대 1회 자동 재다운로드**한다.
- **Exponential Backoff + Jitter:** Google Drive API `403`/`429`/`5xx` 응답 시 공식 권장 방식(`min(base * 2^n + jitter, max_wait)`)으로 재시도한다.

---

## 6. SQLite DB 스키마 확장 설계

기존 `packs`, `assets`, `texture_bundles`, `assets_fts` 테이블은 그대로 유지해 하위 호환성을 지키고, 아래 테이블을 추가한다.

```sql
-- 1. 크기 기반 불변 Storage Pack (~100MB 단위)
CREATE TABLE IF NOT EXISTS storage_packs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pack_key TEXT UNIQUE NOT NULL,            -- 예: sp_runtime_000012_a3f9c01b
    tier TEXT NOT NULL,                       -- 'runtime' | 'source' | 'thumbnails' | 'mixed'
    format TEXT NOT NULL DEFAULT 'zip',       -- 'zip' (향후 'tar.zst' 확장 가능)
    target_bytes INTEGER NOT NULL,
    actual_bytes INTEGER NOT NULL DEFAULT 0,
    file_count INTEGER NOT NULL DEFAULT 0,
    is_oversized INTEGER NOT NULL DEFAULT 0,  -- 단일 파일이 target_bytes 초과 시 1
    sha256 TEXT,
    drive_file_id TEXT,                       -- Google Drive file_id
    drive_path TEXT,                          -- 예: packs/runtime/sp_runtime_000012_a3f9c01b.zip
    source_pack_hint TEXT,                    -- 대표 Source Pack (조회/디버깅 편의용)
    status TEXT NOT NULL DEFAULT 'building',  -- 'building' | 'sealed' | 'uploaded' | 'deprecated'
    created_at TEXT NOT NULL,
    uploaded_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_storage_packs_tier_status ON storage_packs(tier, status);
CREATE INDEX IF NOT EXISTS idx_storage_packs_drive_id ON storage_packs(drive_file_id);

-- 2. 에셋 ↔ Storage Pack 매핑 (중복 파일은 같은 entry_path를 공유)
CREATE TABLE IF NOT EXISTS asset_pack_entries (
    asset_id TEXT NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    variant TEXT NOT NULL,                    -- 'glb' | 'orig' | 'thumbnail'
    storage_pack_id INTEGER NOT NULL REFERENCES storage_packs(id) ON DELETE CASCADE,
    entry_path TEXT NOT NULL,                 -- zip 내부 POSIX 경로
    uncompressed_size INTEGER NOT NULL,
    compressed_size INTEGER NOT NULL DEFAULT 0,
    entry_crc32 INTEGER,
    byte_offset INTEGER,                      -- 향후 HTTP Range 부분 다운로드 확장용
    sha256 TEXT NOT NULL,
    PRIMARY KEY (asset_id, variant)
);

CREATE INDEX IF NOT EXISTS idx_ape_storage_pack ON asset_pack_entries(storage_pack_id);
CREATE INDEX IF NOT EXISTS idx_ape_sha256 ON asset_pack_entries(sha256);

-- 3. 로컬 Storage Pack 캐시 상태 및 교체 점수 관리
CREATE TABLE IF NOT EXISTS pack_cache_state (
    storage_pack_id INTEGER PRIMARY KEY REFERENCES storage_packs(id) ON DELETE CASCADE,
    local_path TEXT NOT NULL,
    cached_bytes INTEGER NOT NULL,
    segment TEXT NOT NULL DEFAULT 'probation', -- 'probation' | 'protected'
    state TEXT NOT NULL DEFAULT 'cached',      -- 'downloading' | 'cached' | 'evicting' | 'corrupt'
    access_count INTEGER NOT NULL DEFAULT 0,
    decayed_score REAL NOT NULL DEFAULT 0.0,
    distinct_assets_hit INTEGER NOT NULL DEFAULT 0,
    first_cached_at TEXT NOT NULL,
    last_accessed_at TEXT NOT NULL,
    last_verified_at TEXT,
    is_pinned INTEGER NOT NULL DEFAULT 0,
    pin_reason TEXT
);

-- 4. 에셋·팩 접근 로그 (캐시 히트율 분석 & 자주 쓰는 에셋 기억)
CREATE TABLE IF NOT EXISTS asset_access_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    asset_id TEXT NOT NULL,
    storage_pack_id INTEGER,
    project_id TEXT,
    engine_profile TEXT,
    cache_hit INTEGER NOT NULL,               -- 1 = hit, 0 = miss
    download_ms INTEGER NOT NULL DEFAULT 0,
    extract_ms INTEGER NOT NULL DEFAULT 0,
    accessed_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_access_log_pack ON asset_access_log(storage_pack_id, accessed_at);
CREATE INDEX IF NOT EXISTS idx_access_log_asset ON asset_access_log(asset_id, accessed_at);
CREATE INDEX IF NOT EXISTS idx_access_log_project ON asset_access_log(project_id, accessed_at);

-- 5. 전역 캐시/동기화 통계 (선택)
CREATE TABLE IF NOT EXISTS vault_kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
```

**하위 호환 파일 해석 우선순위 (`resolve_asset_file` 확장):**
1. **Tier 2 마이크로 캐시** (`cache/extracted/`) 확인
2. **로컬 원본 파일** (`assets.glb_path` / `assets.local_path`) 존재 시 즉시 사용
3. **`asset_pack_entries` → `PackCacheManager`** (로컬 `cache/packs/` 히트 시 추출, 미스 시 Google Drive에서 ~100 MB Storage Pack 다운로드 → 검증 → 추출)
4. (레거시 폴백) 기존 `assets.drive_glb_file_id` / `assets.drive_file_id` 개별 파일 다운로드

---

## 7. Google Drive 저장 구조 및 동기화 전략

### 7.1 원격 디렉터리 레이아웃
```text
GAssetVault/
├── index/
│   ├── vault.db                          # 최신 통합 인덱스 DB (FTS5 + Pack 매핑)
│   ├── vault.db.sha256                   # DB 무결성 체크섬
│   └── thumbnails_manifest.json          # 썸네일 아카이브 목록
├── thumbnails/
│   ├── sp_thumbnails_000001_xxxx.zip     # ~100 MB 단위 (로컬에는 전체 해제 유지)
│   └── ...
└── packs/
    ├── runtime/
    │   ├── sp_runtime_000001_xxxx.zip    # ~100 MB (GLB, 경량 오디오 등)
    │   └── ...
    └── source/
        ├── sp_source_000001_xxxx.zip     # ~100 MB (원본 FBX, 텍스처 등)
        └── ...
```

### 7.2 Synty 75팩 적용 시 예상 효과
| 항목 | 기존 (개별 파일) | 개선 후 (100 MiB Storage Pack) |
| :--- | ---: | ---: |
| `runtime` (`cache/glb/`, ~1.90 GB) | 19,250개 | **약 19~20개** |
| `source` (`vault/`, ~2.36 GB) | 21,280개 | **약 24개** |
| `thumbnails` (~0.49 GB) | 21,182개 | **약 5개** |
| **총 업로드 파일 수** | **약 61,713개** | **약 49~50개 (약 1,200배 감소)** |
| **예상 업로드 소요 시간** | 약 6시간 2분 | **수 분 내외** |
| **로컬 캐시 상한 (25개)** | 관리 불가 | **약 2.5 GiB (전체 runtime 팩 대부분 적재 가능!)** |

### 7.3 업로드·동기화 백엔드 추상화
- **`api` 모드 (`DriveStorage`):** `google-api-python-client` Resumable Upload (`chunksize=32 MiB`) 사용, 업로드 직후 반환되는 `file_id`를 `storage_packs.drive_file_id`에 즉시 기록.
- **`rclone` 모드 (보조/대용량):** `rclone copy` 실행 후 `rclone lsjson` 출력에서 파일명별 `ID`를 파싱해 `storage_packs.drive_file_id`에 일괄 매핑.
- **새 PC(Windows/Linux) 초기 부트스트랩:** `index/vault.db`와 `thumbnails/*.zip`만 내려받아 로컬에 해제하면 약 530 MB만으로 즉시 21,280개 전체 검색·썸네일 탐색 가능.

---

## 8. 모듈 구조 및 설정(`VaultConfig`) 확장

### 8.1 추가/수정 예정 모듈
```text
src/gasset_vault/
├── config.py                    # [수정] pack_* 및 cache_* 설정 추가
├── db/
│   ├── models.py                # [수정] StoragePackRecord, AssetPackEntry, PackCacheState 등 추가
│   └── repository.py            # [수정] 신규 테이블 스키마 및 CRUD/통계 메서드 추가
├── pack/                        # [신규]
│   ├── __init__.py
│   ├── packer.py                # 크기 기반 Bin-Packing, 지역성 정렬, manifest, 혼합 zip 쓰기
│   ├── extractor.py             # Zip Slip 방어 안전 추출, PBR 의존성 동반 추출, SHA-256 검증
│   └── migrator.py              # 기존 vault/ + cache/glb/ + thumbnails/ -> Storage Pack 변환
├── cache/                       # [신규]
│   ├── __init__.py
│   ├── policy.py                # LRU / LFU / Weighted SLRU 점수 계산 및 교체 대상 선정
│   └── manager.py               # PackCacheManager (Single-Flight, Atomic 다운로드, Pin, Prewarm)
├── drive/
│   ├── storage.py               # [수정] Resumable chunksize, Exponential Backoff + Jitter
│   └── rclone.py                # [신규] rclone 래퍼 및 lsjson file_id 동기화
├── service.py                   # [수정] PackCacheManager 경유 추출 + 접근 로그 기록
├── api/app.py                   # [수정] 캐시 상태/Pin/Evict/Prewarm/Pack 엔드포인트 추가
├── mcp/server.py                # [수정] get_cache_status, pin_pack 도구 추가
└── cli.py                       # [수정] pack / cache / sync 서브커맨드 추가
```

### 8.2 `VaultConfig` 추가 환경변수
| 필드명 (`GASSET_VAULT_` 접두어) | 기본값 | 설명 |
| :--- | :--- | :--- |
| `pack_target_bytes` | `104857600` (100 MiB) | Storage Pack 목표 크기 |
| `pack_hard_max_bytes` | `125829120` (120 MiB) | Storage Pack 하드 상한 |
| `pack_tier_mode` | `"split"` | `"split"` (`runtime`/`source`) 또는 `"mixed"` |
| `cache_max_packs` | `25` | 로컬 유지 최대 Storage Pack 수 (20~30 권장) |
| `cache_min_packs` | `20` | 교체 시 내려갈 목표 하한 개수 |
| `cache_max_bytes` | `3221225472` (3 GiB) | 로컬 Pack 캐시 총 용량 상한 |
| `cache_policy` | `"weighted_slru"` | `"lru"`, `"lfu"`, `"weighted_slru"` |
| `cache_half_life_days` | `14.0` | 빈도 점수 시간 감쇠 반감기(일) |
| `extracted_cache_max_bytes` | `536870912` (512 MiB) | Tier 2 개별 추출 파일 마이크로 캐시 상한 |
| `min_free_disk_bytes` | `5368709120` (5 GiB) | 디스크 최소 여유 공간 안전장치 |
| `prefetch_top_k` | `0` | 서버 기동 시 상위 인기 팩 선제 다운로드 개수 |
| `drive_backend` | `"api"` | `"api"` 또는 `"rclone"` |
| `rclone_remote` | `"gdrive:GAssetVault"` | `rclone` 백엔드 사용 시 원격 경로 |

---

## 9. HTTP API, MCP 도구 및 CLI 인터페이스 명세

### 9.1 HTTP API 확장
- **`POST /search` (응답 필드 확장)**
  - 기존 필드 + `description`, `thumbnail_url`, `storage_pack_id`, `pack_size_bytes`, `is_cached`, `estimated_download_bytes`, `access_count`
  - 외부 AI/UI가 검색 단계에서 **로컬에 이미 캐시되어 있어 0초대 임포트 가능한 에셋**을 한눈에 구분할 수 있다.
- **`POST /import` (요청/응답 확장)**
  - 요청:
    ```json
    {
      "asset_id": "74411b69-f169-5327-8fa5-a57d906a0bef",
      "target_dir": "D:/Works/Rust/REngine/assets/imported",
      "engine_profile": "bevy",
      "project_id": "REngine:dungeon_level",
      "include_dependencies": true
    }
    ```
  - 응답:
    ```json
    {
      "asset_id": "74411b69-f169-5327-8fa5-a57d906a0bef",
      "name": "SO_Chair01",
      "engine_profile": "bevy",
      "exported_file": "D:\\Works\\Rust\\REngine\\assets\\imported\\SO_Chair01.glb",
      "relative_asset_path": "SO_Chair01.glb",
      "bounds_meters": [1.2388, 1.2388, 2.2695],
      "pivot": "bottom_center",
      "placement_type": "floor_prop",
      "scale_hint": 1.0,
      "storage_pack_id": 12,
      "cache_hit": false,
      "download_ms": 1420,
      "extract_ms": 18,
      "dependencies": []
    }
    ```
- **`GET /cache/status`**
  - 반환: `cached_pack_count`, `max_packs`, `cached_bytes`, `max_bytes`, `hit_count`, `miss_count`, `hit_rate`, `packs[]` (각 팩의 `pack_key`, `tier`, `segment`, `access_count`, `decayed_score`, `distinct_assets_hit`, `is_pinned`, `last_accessed_at`).
- **`POST /cache/packs/{storage_pack_id}/pin`** — 요청 `{ "reason": "REngine 주력 팩" }` → 교체 제외 고정.
- **`DELETE /cache/packs/{storage_pack_id}/pin`** — 고정 해제.
- **`POST /cache/evict`** — 정책에 따라 수동 캐시 정리 실행 및 확보 용량 반환.
- **`POST /cache/prewarm`** — 요청 `{ "top_k": 5 }` 또는 `{ "pack_ids": [1, 2, 3] }` → 백그라운드 사전 다운로드.
- **`POST /packs/build`** — 미패킹 신규 에셋을 크기 기반 Storage Pack으로 봉인.

### 9.2 MCP 도구 확장
| 도구명 | 역할 |
| :--- | :--- |
| `search_assets` | 검색 + `description`, `bounds_meters`, `is_cached`, `thumbnail_url` 반환 |
| `get_asset_details` | 단일 에셋 전체 메타데이터 + 소속 `storage_pack` 정보 조회 |
| `import_asset` | `engine_profile`, `project_id`, `include_dependencies` 지원 및 캐시 히트/다운로드 결과 반환 |
| `get_cache_status` | 현재 캐시 팩 목록, 히트율, 디스크 사용량 조회 |
| `pin_pack` | 자주 쓰는 팩을 캐시에 고정/해제 |

### 9.3 CLI 명령 확장
```powershell
# 1. 기존 데이터(vault/, cache/glb/, thumbnails/)를 ~100MB Storage Pack으로 변환
gasset-vault pack migrate --target-mb 100 --tier-mode split

# 2. 신규 인제스트된 미패킹 에셋을 Storage Pack으로 빌드
gasset-vault pack build --target-mb 100

# 3. 모든 Storage Pack SHA-256 및 랜덤 엔트리 추출 검증
gasset-vault pack verify --sample 200

# 4. 캐시 현황 / 고정 / 인기 팩 프리워밍 / 수동 정리
gasset-vault cache status
gasset-vault cache pin <storage_pack_id> --reason "REngine Core"
gasset-vault cache unpin <storage_pack_id>
gasset-vault cache prewarm --top 5
gasset-vault cache evict

# 5. Google Drive 동기화 (50개 내외 파일만 고속 전송)
gasset-vault sync push --backend rclone
gasset-vault sync pull-index
```

---

## 10. 기존 Synty 75팩 무손실 마이그레이션 계획

1. **사전 백업:** `D:\Works\GAssetVaultData\vault.db`를 `vault.db.bak`으로 복사.
2. **Dry-Run 계획 확인:** `gasset-vault pack migrate --dry-run`으로 예상 Storage Pack 수, 티어별 크기 분포, 100 MiB 초과 대형 단일 파일 목록을 먼저 출력해 검증.
3. **Storage Pack 생성:** `D:\Works\GAssetVaultData\packed\` 아래에 `runtime/`, `source/`, `thumbnails/` 아카이브 생성 및 `storage_packs` / `asset_pack_entries` 기록. (원본 `vault/`·`cache/glb/`는 삭제하지 않음!)
4. **무결성 검증 (`pack verify`):** 전체 21,280개 에셋의 `asset_pack_entries` 매핑 누락 0건 확인, 각 Pack SHA-256 일치 확인, 샘플 추출 테스트 통과.
5. **Google Drive 업로드:** `packed/`(~50개 파일)와 최신 `index/vault.db` 업로드 및 `storage_packs.drive_file_id` 기록.
6. **격리된 On-Demand 테스트:** 별도 임시 `GASSET_VAULT_DATA_DIR`에 `vault.db`와 `thumbnails/`만 둔 상태에서 `POST /import` 호출 → Storage Pack 1개 자동 다운로드 → 추출 → `cache_hit=false` → 재호출 시 `cache_hit=true` 확인.
7. **로컬 디스크 회수 (사용자 최종 승인 후):** 검증이 끝난 뒤에만 기존 개별 파일(`vault/`, `cache/glb/`)을 정리해 수 GB의 로컬 공간을 회수하고, 20~30개 캐시만 유지한다.

---

## 11. 예외 처리, 보안 및 운영 체크리스트

- **Zip Slip 방어:** 압축 해제 시 엔트리 경로를 정규화하고, `..` 또는 절대 경로가 포함되면 즉시 거부한다.
- **원자적 캐시 갱신:** 다운로드 실패·강제 종료 시 불완전 파일이 캐시로 인식되지 않도록 `.part` 임시 파일 → SHA-256 검증 → `os.replace()` 순서로 처리한다.
- **Windows 파일 잠금 대응:** `cache/packs/*.zip` 교체 시 다른 스레드가 해당 아카이브를 열고 있으면 `in_flight_ref_count > 0` 체크로 건너뛰고, 해제 직후 재시도한다.
- **디스크 풀 방지:** 다운로드 시작 전에 `predicted_bytes + min_free_disk_bytes` 여유 공간을 확인하고 부족 시 선제적으로 비-핀 팩을 정리한다.
- **크로스 플랫폼 경로 규격:** DB의 `entry_path`, `drive_path`는 항상 POSIX 슬래시(`/`) 상대 경로로 저장해 Windows와 Linux가 같은 `vault.db`를 그대로 공유할 수 있게 한다.
- **기존 Google Drive 개별 파일 정리:** 신규 Pack 기반 업로드 및 검증이 끝난 뒤 기존 개별 업로드 폴더는 백업 확인 후 선택적으로 아카이브/정리한다.

---

## 12. 단계별 구현 로드맵 및 완료 기준

### Phase A: DB 스키마 & 설정 확장 — ✅ 완료
- [x] `VaultConfig`에 `pack_*`, `cache_*`, `drive_backend`, `rclone_remote` 필드 추가
- [x] `storage_packs`, `asset_pack_entries`, `pack_cache_state`, `asset_access_log`, `vault_kv` 마이그레이션 SQL 및 CRUD 구현
- **완료 기준:** 기존 DB(`vault.db`)를 파괴하지 않고 테이블 추가 및 기존 `pytest` 5개 테스트 전부 통과

### Phase B: Storage Pack 패커 & 추출기 (`pack/`) — ✅ 완료
- [x] 크기 기반(100 MiB) Bin-Packing + 지역성 정렬 + SHA-256 중복 제거 + 혼합 압축 ZIP64 쓰기 구현
- [x] `manifest.json` 생성 및 `Zip Slip` 방어 안전 추출기 구현
- [x] `gasset-vault pack build`, `pack migrate`, `pack verify` CLI 구현
- **완료 기준:** 테스트 임계값(예: 1 MiB)으로 다중 팩 분할·중복 제거·오버사이즈 단독 팩·추출 무결성 단위 테스트 통과

### Phase C: 로컬 캐시 매니저 (`cache/`) — ✅ 완료
- [x] `LRU`, `LFU`, `Weighted SLRU` 교체 정책 구현 (`policy.py`)
- [x] `PackCacheManager`: Single-Flight 락, `.part` 원자적 다운로드, SHA-256 손상 복구, `Pin`/`Unpin`, `Prewarm`, `min_free_disk_bytes` 가드, Tier 2 추출 마이크로 캐시 구현
- **완료 기준:** FakeDrive 기반 통합 테스트에서 캐시 히트/미스, 스캔 오염 방지(SLRU Protected 유지), Pin 보호, 동시 요청 1회 다운로드, 손상 파일 자동 재다운로드 모두 통과

### Phase D: 서비스·API·MCP 연동 — ✅ 완료
- [x] `service.py`의 `import_asset_to_target`를 `PackCacheManager` 경유로 통합 (+ PBR 텍스처 번들 의존성 동반 추출)
- [x] `POST /search` 응답에 `is_cached`, `pack_size_bytes`, `estimated_download_bytes`, `access_count` 추가
- [x] `/cache/status`, `/cache/packs/{id}/pin`, `/cache/evict`, `/cache/prewarm`, `/packs/build` 엔드포인트 및 MCP 도구 추가
- **완료 기준:** API/MCP 호출만으로 검색(로컬 0ms대) → 캐시 미스 다운로드/추출 → 재요청 캐시 히트 흐름 검증

### Phase E: Google Drive 동기화 (`api` + `rclone`) 및 Synty 75팩 마이그레이션 — ✅ 완료
- [x] `DriveStorage` Resumable Chunk + Exponential Backoff 보강 및 `rclone` 백엔드(`lsjson` 기반 `drive_file_id` 매핑) 구현
- [x] Synty 75팩 대상 `pack migrate` → `pack verify` → Google Drive 업로드 → 격리 환경 On-Demand 테스트 완료
- **완료 기준:** ~50개 파일 업로드 및 새 임시 디렉터리에서 100 MB Pack 단위 자동 다운로드·임포트 성공

### Phase F: 실사용 튜닝 & 고도화 (선택) — ⬜ 예정
- [ ] `REngine` AI 레벨 디자인 실작업 로그 기반 `cache_max_packs` / `half_life_days` / 가중치 튜닝
- [x] 웹 3D 뷰어(`src/gasset_vault/web/index.html`)에 캐시 배지(Cached / Remote 100MB), Pin 토글, 캐시 히트율 대시보드 추가 *([ui_tray_and_local_storage_plan.md](file:///d:/Works/Python/GAssetVault/docs/ui_tray_and_local_storage_plan.md)에서 완료)*
- [ ] (선택) 비압축 `ZIP_STORED` 멤버 대상 HTTP `Range` 단일 파일 부분 다운로드 하이브리드 모드 도입

---

## 13. 목표 성능 지표 (KPI)

| 지표 | 목표치 |
| :--- | :--- |
| Google Drive 업로드 파일 수 (Synty 75팩) | 약 61,713개 → **~50개 이하** |
| 검색 API 응답 시간 (`POST /search`) | **< 50 ms** (100% 로컬) |
| Import 응답 시간 — Tier 2 히트 | **< 20 ms** |
| Import 응답 시간 — Tier 1 캐시 히트 (압축 해제) | **< 200 ms** |
| Import 응답 시간 — 캐시 미스 (100 MiB 다운로드 기준, 500 Mbps~1 Gbps) | **약 1~3초 다운로드 + 추출** |
| 목표 캐시 히트율 (20~30개 캐시, 지역성 패킹 + SLRU) | **80% 이상** |
