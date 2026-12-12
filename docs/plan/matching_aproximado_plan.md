# Plano de implementação — Matching aproximado com confiança

Evolução da comparação de preços para além do EAN exato, adicionando
correspondência aproximada com score, badge no frontend, revisão e registro
persistente de `match_type`/`match_score`.

---

## 1. Objetivo

Aumentar a quantidade de produtos comparáveis entre supermercados sem criar
comparações erradas, entregando:

1. **Camada exata por EAN** — comportamento atual, `match_score = 1.0`,
   aprovação automática.
2. **Camada aproximada** — marca + quantidade + categoria (quando disponível) +
   similaridade de tokens, com thresholds de confiança.
3. **Badge de correspondência aproximada** no frontend, incluindo score.
4. **Revisão de candidatos** antes de expor correspondências de menor confiança.
5. **Persistência de `match_type` e `match_score`** no schema SQLite.

A arquitetura unidirecional permanece:
coletor → `RawOffer` → normalização → SQLite → FastAPI somente leitura → SPA.

---

## 2. Diagnóstico dos dados atuais

Levantamento em `data/offers.db`:

| Dado | Savegnago | Jaú Serve |
| --- | ---: | ---: |
| Produtos | 601 | 626 |
| Com EAN válido | 573 | 594 |
| EANs em comum entre as duas redes | **35** | |
| `brand` preenchida | sim | **0 produtos** |
| Categoria | específica | **`Promocoes e Ofertas` em 100%** |
| `unit` | `un`/`kg` | **`un` em 100%** |

### 2.1 Consequências

1. A regra “mesma marca + unidade + categoria + similaridade” **não funciona
   hoje entre Savegnago e Jaú Serve**: o Jaú não fornece marca, categoria
   específica nem unidade.
2. `products.unit` não é confiável. O Jaú usa `un` para tudo e o Savegnago usa
   `kg` até em pães cujo nome diz `250g`. A quantidade precisa ser extraída do
   nome.
3. Similaridade de tokens sozinha gera falsos positivos. Em um experimento
   rápido, pares com score ≥ 0,70 incluíam:
   - `Puro Alho Sabah 400g` × `Grao Bico Siamar 400g`
   - `Ameixa Nacional 500g` × `Amido de Milho Maizena 500g`
   - `Salgadinho Batata Pimenta Sedna Tubo 110g` ×
     `Salgadinho Elma Chips Doritos Dinamita Pimenta Mexicana 110g`
4. EAN conflitante é um caso real:
   - nomes idênticos com EANs diferentes
     (`Cerveja Crystal Lata 350ml`);
   - produtos equivalentes com EANs diferentes
     (ex.: Chamyto 450g com 6 unidades).
   Nunca devemos ignorar silenciosamente um EAN divergente.
5. O ganho real depende mais de enriquecer marca/quantidade e de revisão humana
   do que simplesmente baixar o threshold.

### 2.2 Estimativa de impacto

Com os dados atuais, o matching exato cobre 35 EANs. O matching aproximado com
marca + quantidade + similaridade estrita gerou poucos pares no experimento,
porque o Jaú não tem marca. Sem os gates, aparecem dezenas de candidatos, mas
com falsos positivos claros.

Portanto, o plano não deve prometer “multiplicar bastante” antes de resolver
marca/quantidade do Jaú e validar a precisão com revisão.

---

## 3. Estratégia de matching em camadas

### 3.1 Camada 1 — EAN exato

Manter o comportamento atual:

- `match_type = "ean"`
- `match_score = 1.0`
- aprovação automática
- zero falso positivo conceitual

### 3.2 Camada 2 — Correspondência aproximada assistida

Usar gates rígidos + score, não apenas similaridade textual.

#### Gates obrigatórios

- Produtos de supermercados diferentes.
- Nunca dois produtos do mesmo supermercado no mesmo grupo.
- Se ambos têm EAN e eles são diferentes → **nunca aprovar automaticamente**;
  no máximo `pending` para revisão manual.
- Marcas conhecidas e diferentes → rejeitar.
- Quantidade extraída do nome (`500g`, `1,5L`, `6 unidades`, etc.) conhecida e
  diferente → rejeitar.
- Categoria só bloqueia quando **ambas** são específicas e diferentes
  (`Biscoitos Doces` × `Biscoitos Salgados`).
- Similaridade de tokens acima do mínimo.
- Resolução um-para-um: no máximo um produto por supermercado dentro do grupo.

#### Enriquecimento necessário

Criar `app/processing/matching.py` com funções puras para:

- normalizar texto (acentos, caixa, pontuação);
- remover palavras de embalagem (`pote`, `caixa`, `sache`, `refil`, `squeeze`,
  `vidro`, `pacote`, etc.);
- extrair quantidade e unidade canônica do nome (gramas, mililitros, unidades);
- inferir marca ausente a partir de um léxico construído com as marcas já
  presentes no banco;
- calcular similaridade combinando Jaccard de tokens e
  `difflib.SequenceMatcher`, sem nova dependência.

#### Score

Score composto e explicável:

```text
score = 0.55 * similaridade_nome
      + 0.25 * compatibilidade_marca
      + 0.15 * compatibilidade_quantidade
      + 0.05 * compatibilidade_categoria
```

Regras de segurança:

- Se marca ou quantidade forem desconhecidas, o score máximo fica limitado a
  `0.85` → nunca aprova automaticamente.
- Autoaprovação somente com todos os gates rígidos e score ≥ `0.90`.
- `0.75–0.90` → `pending`, para revisão.
- Abaixo de `0.75` → descartar.

Os limites ficam em `app/config.py` e `.env.example`:

- `matching_min_score`
- `matching_auto_score`
- `matching_require_brand`
- `matching_require_quantity`

#### Resolução de grupos

- EANs iguais formam grupos primeiro.
- Candidatos aproximados entram por blocking por quantidade, marca e categoria
  para evitar O(n²) cego.
- Evitar transitividade perigosa: se juntar A–B e B–C colocar dois produtos do
  mesmo mercado ou EANs conflitantes no grupo, rejeitar a aresta.
- Rebuild idempotente, preservando decisões manuais (`accepted`/`rejected`) por
  par de produtos.
- Full rebuild via CLI em vez de cálculo em tempo de leitura.

---

## 4. Schema

Sem `ALTER TABLE`, porque `init_db()` só aplica DDL idempotente. Criar duas
tabelas novas em `app/persistence/schema.sql`.

### 4.1 `product_matches`

Aresta auditável e decisão de revisão por par de produtos.

```sql
CREATE TABLE IF NOT EXISTS product_matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    group_key TEXT NOT NULL,
    product_a_id INTEGER NOT NULL,
    product_b_id INTEGER NOT NULL,
    match_type TEXT NOT NULL CHECK (match_type IN ('ean', 'name_similarity')),
    match_score REAL NOT NULL CHECK (match_score >= 0 AND match_score <= 1),
    match_status TEXT NOT NULL CHECK (
        match_status IN ('auto', 'pending', 'accepted', 'rejected')
    ),
    evidence TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    reviewed_at TEXT,
    review_note TEXT,
    FOREIGN KEY (product_a_id) REFERENCES products(id) ON DELETE CASCADE,
    FOREIGN KEY (product_b_id) REFERENCES products(id) ON DELETE CASCADE,
    UNIQUE (product_a_id, product_b_id),
    CHECK (product_a_id < product_b_id)
);
```

### 4.2 `product_match_assignments`

Materialização do grupo final por produto, usada pela comparação.

```sql
CREATE TABLE IF NOT EXISTS product_match_assignments (
    product_id INTEGER PRIMARY KEY,
    group_key TEXT NOT NULL,
    match_type TEXT NOT NULL,
    match_score REAL NOT NULL,
    match_status TEXT NOT NULL,
    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
);
```

### 4.3 Regras

- Apenas `auto` e `accepted` viram assignment por padrão.
- `pending` fica fora da API pública e é consumido pelo fluxo de revisão.
- Produtos com EAN continuam usando o fallback atual por EAN quando não houver
  assignment.
- Produtos sem assignment e sem EAN continuam como grupo individual.
- Criar índices em `product_a_id`, `product_b_id`, `group_key` e
  `match_status`.
- Atualizar `tests/unit/test_schema.py` com as novas tabelas.

---

## 5. Job de matching e revisão

### 5.1 Serviço

Novo `app/services/matching.py`:

```python
def rebuild_product_matches(conn, settings) -> MatchReport: ...
```

Responsabilidades:

1. Carregar produtos com oferta ativa.
2. Gerar grupos exatos por EAN.
3. Gerar candidatos aproximados.
4. Pontuar, aplicar gates e resolver conflitos.
5. Persistir `product_matches`.
6. Reconstruir `product_match_assignments` a partir de `auto` + `accepted`.
7. Preservar decisões manuais anteriores.

### 5.2 CLI

Adicionar em `app/cli.py`:

```bash
uv run python -m app.cli match
uv run python -m app.cli match --dry-run --limit 100
uv run python -m app.cli matches pending --min-score 0.75
uv run python -m app.cli matches accept 12 --note "mesma embalagem"
uv run python -m app.cli matches reject 15 --note "marca diferente"
```

O `--dry-run` deve imprimir nome, marca, quantidade, score e evidências dos
candidatos para validar precisão antes de expor.

Gate explícito: **só habilitar a exibição pública depois de revisar uma amostra
e confirmar precisão alta na faixa de autoaprovação**.

---

## 6. API

### 6.1 Schemas

Em `app/domain/schemas.py`:

- `ComparisonMatchType = Literal["ean", "name_similarity"]`
- adicionar em `ProductComparisonOut`:
  - `match_score: float = 1.0`
  - `match_status: Literal["auto", "accepted", "pending"] = "auto"`
- opcionalmente, por oferta em `ComparisonOfferOut`, `match_type` e
  `match_score` quando o grupo for misto.

### 6.2 Repositório

Em `app/persistence/repositories.py`:

- `list_product_comparisons` e `compare_product` passam a agrupar por
  `COALESCE(assignment.group_key, 'ean:' || ean, 'product:' || id)`;
- `match_type` do grupo: `"name_similarity"` se qualquer membro for aproximado;
  `match_score`: mínimo das arestas;
- filtros `q`, `category`, `supermarket` e `min_supermarkets` continuam valendo
  sobre o grupo;
- `CategoryRepository.list_with_offer_counts(only_comparable=True)` usa a mesma
  lógica.

### 6.3 Endpoints

Em `app/api/routers/products.py`:

- `include_approximate: bool = True` (inclui `auto` + `accepted`);
- `include_pending: bool = False` (para uma futura tela de revisão);
- manter `match_type="ean"` para grupos exatos.

A API continua **somente leitura**. Revisão por CLI preserva a arquitetura atual.

---

## 7. Frontend

- `frontend/src/api/types.ts`: `ComparisonMatchType = "ean" | "name_similarity"`,
  `match_score`, `match_status`.
- `ComparisonCard`:
  - EAN exato → badge atual `EAN ...`;
  - aproximado → badge de atenção: `Correspondência aproximada · 87%`;
  - se `pending` for exibido → `Sugestão · 79%`;
  - aviso curto: “Confira marca, embalagem e quantidade”.
- `ComparisonPage` e `ComparisonFilterBar`: opção “Incluir correspondências
  aproximadas”.
- `ProductDetailPage`: trocar o texto “Preços do mesmo EAN” por “Preços do mesmo
  produto” e mostrar o badge quando aplicável.
- `ComparisonEmptyState`: explicar que produtos sem EAN também podem aparecer
  por correspondência aproximada.
- Reutilizar `Badge` existente; adicionar variante visual de atenção se
  necessário.
- Atualizar testes de componentes e páginas.

---

## 8. Testes

### 8.1 Backend

- `tests/unit/test_matching.py`:
  - normalização de texto e remoção de tokens de embalagem;
  - extração de quantidade/unidade;
  - inferência de marca;
  - cálculo de score;
  - gates de marca, quantidade, categoria e EAN conflitante;
  - preservação de decisões manuais.
- `tests/integration/test_repositories.py`:
  - grupo aproximado;
  - grupo misto EAN + aproximado;
  - exclusão de dois produtos do mesmo supermercado;
  - `pending` oculto;
  - filtros e `min_supermarkets`.
- `tests/integration/test_api.py`:
  - novos campos na resposta;
  - `include_approximate` e `include_pending`.
- `tests/unit/test_schema.py`:
  - criação de `product_matches` e `product_match_assignments`.

### 8.2 Frontend

- `ComparisonCard.test.tsx`: badge aproximado e score.
- `ComparisonPage.test.tsx`: filtro/param `include_approximate`.
- `ProductDetailPage.test.tsx`: seção com correspondência aproximada.
- `client.test.ts`: serialização do novo parâmetro.

### 8.3 Comandos

```bash
uv run ruff check .
uv run pytest
cd frontend && npm run lint && npm run test && npm run build
uv run python scripts/e2e_comparison_smoke.py
```

---

## 9. Ordem de implementação

1. Criar branch `dev/matching-aproximado` a partir de `dev/main`.
2. Criar `app/processing/matching.py` + testes unitários com casos reais do
   banco.
3. Criar schema (`product_matches`, `product_match_assignments`) e
   `ProductMatchRepository`.
4. Criar `app/services/matching.py` e comandos CLI, com `--dry-run`.
5. Rodar dry-run no banco atual, revisar amostra e calibrar thresholds.
6. Expor os campos e parâmetros na API.
7. Atualizar `CategoryRepository` e consultas de comparação.
8. Atualizar frontend, tipos, badges e filtros.
9. Testes de integração, E2E e documentação no README.
10. Commits locais; **sem push**.

---

## 10. Commits sugeridos

- `feat: add product matching schema and scoring`
- `feat: add approximate matching service and CLI`
- `feat: expose approximate matches in comparison API`
- `feat: add approximate match badge and filter`
- `test: cover approximate matching and review flow`
- `docs: document approximate matching`

---

## 11. Decisões pendentes

1. **Onde fica a revisão?** Recomendação: CLI (`matches accept/reject`),
   mantendo a API somente leitura. Se houver botões de revisão no frontend,
   será necessário adicionar um endpoint de escrita/admin e assumir uma exceção
   explícita à arquitetura atual.
2. **Pendentes aparecem no frontend?** Recomendação: não; mostrar apenas `auto`
   e `accepted` com badge. Pendentes ficam no CLI.
3. **EANs divergentes:** confirmar que nunca serão autoaprovados, apenas
   revisão manual.
4. **Thresholds iniciais:** sugestão `0.90` para auto e `0.75` para revisão.
   Calibrar após o primeiro dry-run.

---

## 12. Riscos e mitigação

| Risco | Mitigação |
| --- | --- |
| Falsos positivos por similaridade textual | Gates de marca/quantidade/categoria + revisão + badge explícito |
| Metadados ausentes no Jaú Serve | Inferência de marca/quantidade a partir do nome; categoria opcional |
| EAN divergente | Nunca autoaprovar; apenas revisão manual |
| Grupos transitivos incorretos | Union-find com validação de mesmo supermercado e conflito de EAN |
| Rebuild apagar decisões manuais | Preservar `accepted`/`rejected` por par de produtos |
| `products.unit` incorreta | Extrair quantidade do nome, ignorando `unit` como fonte de verdade |
| Banco existente sem as novas tabelas | `init-db` cria tabelas de forma idempotente; não há migração de colunas |
| Performance | Full rebuild offline com blocking; leitura usa assignments indexados |
