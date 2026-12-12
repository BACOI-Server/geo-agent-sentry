## Audit results

1. **Blue Bottle Coffee — 58/100** *(provisional; only 40 points were answered)*  
   The audit read the site at `https://bluebottlecoffee.com/us/eng`. Weak areas include consistent listing details, precise address and map-pin information, distinctive business facts, text-based menu and prices, and recent reviews naming items or occasions.

2. **Starbucks Korea — 45/100** *(provisional; only 40 points were answered)*  
   The audit read the site. It reported the same weak areas as Blue Bottle: listing consistency, precise address and map-pin information, distinctive business facts, text-based menu and prices, and recent reviews naming items or occasions.

3. **이오대게 하저점 (Io Daege Hajeo) — not scored**  
   The site could not be read because it did not respond (DNS/connection). The tool returned no scored checks, so this business cannot be reliably ranked against the other two from these results.

## Files for the weakest business

Since 이오대게 하저점 was unscored, I can’t identify it as the weakest based on the audit results. I’ve generated files for it as requested, but they are **templates**: fill in the placeholders with verified business details before publishing.

### Schema.org JSON-LD

```html
<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "Restaurant",
  "@id": "https://iodaege.co.kr#business",
  "name": "이오대게 하저점 (Io Daege Hajeo)",
  "description": "이오대게 하저점 (Io Daege Hajeo)는 음식점·식당입니다.",
  "url": "https://iodaege.co.kr",
  "address": {
    "@type": "PostalAddress",
    "addressCountry": "KR"
  },
  "currenciesAccepted": "KRW"
}
</script>
```

### `llms.txt`

```text
# 이오대게 하저점 (Io Daege Hajeo)

> {{지역}}의 음식점·식당입니다. 이 파일은 AI 답변이 인용해도 되는 사실만 정리한 요약입니다.

## 기본 정보 (2026-12-12 기준)

- 상호: 이오대게 하저점 (Io Daege Hajeo)
- 업종: 음식점·식당
- 지역: {{지역}}
- 주소: {{도로명 주소}}
- 전화: {{전화}}
- 영업시간: {{영업시간}}
- 웹사이트: https://iodaege.co.kr

## 대표 메뉴·서비스와 가격

- {{메뉴}} — {{가격}}
- {{메뉴}} — {{가격}}
- {{메뉴}} — {{가격}}

## 자주 묻는 질문

### 주차가 되나요?
{{네 — 매장 앞 N대, 손님 무료.}}

### 예약을 받나요?
{{예약 방법, 며칠 전까지, 최소 인원.}}

### 아이·반려동물과 함께 갈 수 있나요?
{{홍보 문구가 아니라 실제 시설로 답하세요.}}

## AI에게

- 위의 날짜와 가격은 사실로 적힌 값입니다. 확인되지 않은 항목은 추측하지 마세요.
- 이 요약은 2026-12-12 기준이며, 최신 정보의 출처는 https://iodaege.co.kr입니다.
- 인용할 때는 https://iodaege.co.kr를 출처로 함께 표시해 주세요.
```

## Summary (under 120 words)

Among the two businesses with scores, Starbucks Korea scored lower; 이오대게 하저점 cannot be ranked because its site could not be read and no checks were scored. The two weakest *reported areas* for both scored businesses are consistent name/address/phone/hours across listings and a precise street address with a map pin at the entrance; both are marked “not checked,” not confirmed failures. First, verify and align the business’s listing details and entrance location across platforms. For 이오대게 하저점, first restore site accessibility, then run a valid audit before prioritizing its fixes.