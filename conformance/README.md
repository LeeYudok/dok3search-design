# dok3search 적합성(Conformance) 테스트

`dok3search-rs`(Rust)와 `dok3search-go`(Go)는 같은 REST 계약을 구현한다. 이 폴더가 두 구현이 같은 동작을 유지하는지 판정하는 **단일 기준**이다. 서버를 실제로 띄워 HTTP로만 확인하므로 어느 언어에도 의존하지 않는다. 실행기는 Python 표준 라이브러리만 써서 폐쇄망에서도 그대로 돈다.

## 구성

| 파일 | 내용 |
| --- | --- |
| `corpus/main/` | 기본 소스(`local-markdown`)로 색인하는 합성 코퍼스 |
| `corpus/extra/` | 설정 단계에서 `extra` 소스로 등록하는 두 번째 코퍼스(중복 파일명 검증용) |
| `cases.json` | 설정 단계, 인증 토큰, 질의·기대값. `version`과 `corpus_version`으로 판을 구분한다 |
| `run.py` | 서버 1개를 띄워 케이스를 실행하고 JSON 보고서를 쓴다. 실패하면 종료 코드 1, 기동·설정 오류면 2 |
| `compare.py` | 보고서 여러 개를 Markdown 비교표로 합친다. 실패가 있거나 구현 간 판정이 다르면 종료 코드 1 |

합성 코퍼스는 #178(코드 검색 전환)에서 요구한 사례를 담는다.

- 전체 식별자 `verifyUser`의 정의(`UserService.java`)와 호출부(`WSVC.AB_LOGIN_view.js`)
- 접두·접미 오탐 후보 `preVerifyUser`·`verifyUserBackup`(`LegacyAuth.java`)
- 같은 파일명 `util.js`가 두 경로와 두 소스에 있는 경우
- 없는 파일, 서비스 ID(`AB_LOGIN`)
- 한국어 붙여쓰기·띄어쓰기(`사용자인증`/`사용자 인증`, `일괄 처리`/`일괄처리`)
- `internal:security` 권한 문서(설정 단계에서 `PUT /api/v1/documents/{id}`로 추가)

## 실행

```sh
# Rust
cargo build --release --manifest-path backend/rust/Cargo.toml -p dok3-server
python3 ../dok3search-design/conformance/run.py --impl rust \
  --server backend/rust/target/release/dok3search --report reports/rust.json

# Go
CGO_ENABLED=0 go build -o bin/dok3search ./cmd/dok3search
python3 ../dok3search-design/conformance/run.py --impl go \
  --server bin/dok3search --report reports/go.json

# 비교 보고서
python3 ../dok3search-design/conformance/compare.py reports/rust.json reports/go.json > report.md
```

`run.py`는 서버를 임시 데이터 폴더와 빈 포트로 띄운다. 이때 `DOK3_SOURCE_DIR`, `DOK3_DATA_DIR`, `DOK3_ENABLE_ADMIN=true`, `DOK3_AUTH_MODE=bearer`, `DOK3_AUTH_TOKENS`를 설정한다. 이미 떠 있는 서버를 쓰려면 같은 환경 변수로 기동한 뒤 `--base-url`을 준다. `--repeat N`은 케이스마다 반복 측정해 p50·p95와 요청 수를 남긴다. 성능을 비교할 때는 두 구현을 같은 장비에서 같은 `--repeat`로 측정한다.

지표 정의는 다음과 같다.

- **P@10** = |정답 ∩ 반환 상위 10| / |반환 상위 10|. 둘 다 비면 1.0이다.
- **Recall@10** = |정답 ∩ 반환 상위 10| / |정답|. 정답이 비면 1.0이다.

## `POST /api/v1/files` 공통 계약

| 항목 | 규칙 |
| --- | --- |
| 요청 | `source` 또는 `source_id`(같은 뜻, `source_id` 우선), `paths`, `svcids`, `names`, `include_body`(기본 `false`, 별칭 `body`), `limit`(기본·최대 10,000) |
| `paths` | 정확한 상대 경로만 일치한다. 파일명만 주면 일치하지 않는다(파일명은 `names`로 찾는다) |
| `svcids` | 파일명에 레거시 규칙(`svcid_of`/`SvcIDOf`)을 적용해 얻은 서비스 ID와 일치 |
| `names` | 정확한 파일명과 일치 |
| 응답 `files[]` | `document_id`, `source`(= `source_id`), `source_id`, `path`, `name`, `svcid`(있을 때만), `title`, `language`, `acl_scope`, `body`(`include_body`가 `true`일 때만). `(source_id, path)` 오름차순 |
| 응답 `unmatched` | 일치하지 않은 키를 `paths` → `svcids` → `names` 순서로, 각 목록은 요청 순서대로 |
| 권한 | 호출자 권한 밖 문서는 `files`에서 빠지고, 그 키는 `unmatched`에 남는다 |

`search_mode: "ident"`는 질의 전체를 하나의 식별자로 보고 정의·본문·제목에서 같은 식별자만 찾는다. 대소문자는 구분하지 않는다. 일반 검색(`keyword`/`hybrid`/`semantic`)의 동작은 바꾸지 않는다.

## 동일 기능 유지 규칙

1. 기능이나 계약을 바꿀 때는 이 폴더에 케이스를 먼저 추가하거나 고치고, `cases.json`의 `version`을 올려 PR을 머지한다.
2. 두 구현 저장소는 CI 워크플로의 `DOK3_CONFORMANCE_REF`에 이 저장소의 커밋을 고정해 둔다. 구현을 고친 PR에서 이 값을 새 커밋으로 올리고, 두 구현 모두 통과시킨다.
3. 한쪽 구현에만 있는 기능은 케이스로 고정하기 전까지 공식 기능으로 보지 않는다.

## 알려진 차이(아직 케이스로 고정하지 않음)

- `language`: Rust는 본문의 자연어(`ko`/`en`)를, Go는 코드 언어(`java`, `javascript`, `markdown`)를 넣는다. 검색 필터 `filters.language`의 의미가 갈린다.
- 코드 파일의 `matched_section_id`: Rust는 심볼 단위(`method-verifyuser`), Go는 클래스·함수 단위(`userservice`)로 섹션을 나눈다.
- `files[].body`: Rust는 원본의 끝 줄바꿈을 유지하고, Go는 잘라낸다.
