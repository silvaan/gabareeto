# gabareeto

**Um golden set versionado para comparar modelos exatamente nos mesmos exemplos.**
Um arquivo SQLite, sem servidor, sem infraestrutura. [Read in English](https://github.com/silvaan/gabareeto/blob/main/README.md).

Você guarda seus exemplos (entrada + resposta esperada) num golden set. Quando quer
medir algo, **congela** os exemplos num benchmark. Todo modelo, prompt ou versão de
agente que você **roda** nesse benchmark vê exatamente as mesmas versões dos exemplos.
Assim, quando você **compara** dois runs, a diferença vem do modelo, não dos dados.

```python
import gabareeto

gs = gabareeto.open("evals.db")
gs.add("Qual é a capital da França?", "Paris")
gs.add("2 + 2 = ?", "4")
bench = gs.freeze("v1")

run_a = gs.run(bench, model="pequeno", fn=modelo_pequeno, scorers=[gabareeto.exact_match])
run_b = gs.run(bench, model="grande", fn=modelo_grande, scorers=[gabareeto.exact_match])

cmp = gs.compare(run_a, run_b, scorer="exact_match")
print(cmp.mean_a, cmp.mean_b, cmp.improved, cmp.worsened)
```

Serve para qualquer coisa que transforme uma entrada numa saída: RAG, classificação,
extração, agentes.

- **Nada é sobrescrito.** Editar um exemplo cria uma nova versão, remover marca o exemplo
  como removido, e os benchmarks continuam apontando para as versões que congelaram.
- **Erros não param um run.** Um exemplo que falhou fica registrado, e `resume` tenta de
  novo só as falhas.
- **O núcleo usa só a biblioteca padrão do Python.** A interface web é um extra opcional
  que apenas chama a API pública.

## Instalação

```bash
pip install gabareeto           # biblioteca e linha de comando
pip install "gabareeto[web]"    # mais a interface web local
```

Python 3.10 ou mais novo.

## Conceitos

| Termo | Significado |
|---|---|
| **Golden set** | Um arquivo `.db` com exemplos, benchmarks, runs e notas. |
| **Exemplo** | Um `input`, uma resposta `expected` e `metadata` livre. Cada edição cria uma versão. |
| **Benchmark** | Um conjunto nomeado e imutável de pares (exemplo, versão), criado com `freeze`. |
| **Run** | Um modelo num benchmark: um nome (`model`), um `config` JSON livre e uma data. |
| **Output** | O que o modelo devolveu para um exemplo, ou o erro que levantou. |
| **Score** | Uma nota de 0 a 1 dada por um scorer, com comentário opcional. |

Entradas, respostas esperadas, saídas e metadados podem ser qualquer valor JSON: texto,
números, listas ou objetos.

## Uso

### Exemplos

```python
gs = gabareeto.open("evals.db")

ex = gs.add("A loja abre aos domingos?", "Sim, das 10h às 16h.",
            metadata={"assunto": "horário"})
ex = gs.edit(ex.id, ex.version, expected="Sim, das 10h às 18h.")   # versão 2
gs.history(ex.id)        # [versão 1, versão 2]
gs.remove(ex.id)         # fica no histórico, fora dos próximos benchmarks
gs.examples(search="loja")
```

`edit` recebe a versão em que você baseou a mudança e recusa com `VersionConflict` se
outra versão foi salva nesse meio-tempo. Salvar sem mudança não cria versão. Um exemplo
removido não pode ser editado.

### Benchmarks

```python
bench = gs.freeze("v1")                     # todos os exemplos ativos, na versão atual
smoke = gs.freeze("smoke", example_ids=[1, 2, 3])
gs.benchmarks()
gs.benchmark_examples("v1")                 # as versões congeladas, mesmo após edições
```

### Runs

```python
def meu_modelo(input):
    return chamar_meu_modelo(input)         # qualquer função: entrada vira saída

run = gs.run("v1", model="pequeno-prompt-2", fn=meu_modelo,
             scorers=[gabareeto.exact_match], config={"temperature": 0})
print(run.done, run.errors, run.pending)
```

`fn` é chamada uma vez por exemplo. Se levantar uma exceção, o erro é guardado e o run
segue. Continue o run depois com a mesma `fn`; só os exemplos sem saída bem-sucedida são
chamados de novo:

```python
run = gs.resume(run, fn=meu_modelo, scorers=[gabareeto.exact_match])
```

Os runs executam um exemplo por vez. Uma nova tentativa acrescenta uma saída; vale a
mais recente.

### Scorers

Um scorer é uma função com nome `(input, expected, output, metadata) -> float`, entre 0
e 1. O nome da função é o nome do scorer. O único scorer embutido é `exact_match`: ele
compara valores JSON e ignora espaços nas pontas do texto.

```python
def field_accuracy(input, expected, output, metadata):
    return sum(output.get(k) == v for k, v in expected.items()) / len(expected)

def cita_fonte(input, expected, output, metadata):
    return float(metadata["fonte"] in output)
```

Um **LLM como juiz** é só um scorer que chama um modelo. O gabareeto não traz um pronto,
então o prompt e o provedor ficam sob seu controle:

```python
def juiz(input, expected, output, metadata):
    veredito = chamar_llm(
        f"Pergunta: {input}\nResposta de referência: {expected}\nResposta: {output}\n"
        "A resposta concorda com a referência? Responda exatamente SIM ou NAO."
    )
    return 1.0 if veredito.strip().upper().startswith("SIM") else 0.0
```

Se um scorer levantar uma exceção, a saída fica sem nota, aparece um aviso, e `resume`
calcula as notas que faltam depois.

**Notas humanas** usam o scorer `human` com 1 (correto), 0,5 (parcial) ou 0
(incorreto). Dê as notas na revisão cega da interface web, ou pelo código:

```python
for out in gs.outputs(run):
    gs.score(out.id, 1, comment="conferido pela Ana")
```

Dar nota de novo acrescenta uma nota; vale a mais recente de cada scorer.

### Comparar

```python
cmp = gs.compare(run_a, run_b, scorer="exact_match")
cmp.mean_a, cmp.mean_b              # médias nos exemplos com nota nos dois runs
cmp.improved, cmp.worsened, cmp.same
cmp.incomplete                      # exemplos sem nota em algum dos runs
for row in cmp.rows:                # lado a lado, na ordem do benchmark
    print(row.example.input, row.score_a, row.score_b, row.status)
```

Os dois runs precisam ser do mesmo benchmark (senão, `BenchmarkMismatch`), e a comparação
é feita com um scorer por vez.

## Conectando modelos e agentes

Não há integrações com provedores: qualquer coisa que você chama em Python é um modelo.

```python
# Um LLM pelo SDK do seu provedor (adapte a chamada ao seu cliente)
def responder(pergunta):
    return cliente_llm.complete(pergunta)

# Um agente servido por HTTP, só com a biblioteca padrão
import json, urllib.request

def agente(mensagem):
    request = urllib.request.Request(
        "http://localhost:8080/chat",
        data=json.dumps({"message": mensagem}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=120) as response:
        return json.load(response)["answer"]

# Um agente com memória de conversa: uma conversa nova para cada exemplo
import uuid

def agente_limpo(mensagem):
    return meu_agente.invoke(mensagem, thread_id=str(uuid.uuid4()))
```

Coloque o nome do modelo, a versão do prompt e os parâmetros em `config`, para que cada
run registre como foi produzido.

## Onde ficam os golden sets

`gabareeto.open("support-faq")` abre `support-faq.db` na pasta indicada pela variável de
ambiente `GABAREETO_DIR`, ou na pasta atual. Um caminho que termina em `.db` ou que contém
`/` é usado como está. O arquivo é criado se não existir.

```bash
export GABAREETO_DIR=~/evals
```

## Linha de comando

```bash
gabareeto import support-faq dados.csv     # adiciona exemplos de um CSV
gabareeto export support-faq saida.csv     # grava os exemplos ativos num CSV
gabareeto ui                               # interface web com todos os sets de GABAREETO_DIR
gabareeto ui support-faq --port 8001       # abre um set (criado se não existir)
```

**Formato do CSV:** uma coluna `input`, uma coluna `expected` opcional, e qualquer outra
coluna vira metadado. Separado por vírgula ou ponto e vírgula, UTF-8 com ou sem BOM.
Linhas vazias e entradas que já existem entre os exemplos ativos são puladas e contadas.

## Interface web

`pip install "gabareeto[web]"` e depois `gabareeto ui`. Roda em `127.0.0.1`, sem login,
sem build e sem CDN. A interface está em inglês.

- **Home:** todos os golden sets da pasta, e um formulário para criar um (opcionalmente a partir de um CSV).
- **Overview:** o próximo passo deste set, de adicionar exemplos até comparar runs.
- **Examples:** adicionar, editar, remover, buscar, importar CSV, e o histórico de cada exemplo com diferenças.
- **Benchmarks:** congelar exemplos e ver o que mudou desde cada benchmark.
- **Runs:** progresso e erros, atualizados enquanto um script roda.
- **Review:** revisão humana cega: o modelo fica oculto e os exemplos vêm em ordem aleatória.
  Teclas `1` correto, `2` parcial, `3` incorreto, `S` pular.
- **Compare:** um resumo em uma frase, filtros (pior, melhor, empate, incompleto) e exportação em CSV.

Os runs são iniciados pelo código, não pela interface. Você pode deixar a interface aberta
enquanto um script grava no mesmo arquivo: o SQLite roda em modo WAL.

## Exemplos executáveis

Os dois rodam sem chave de API:

```bash
python examples/ticket_routing.py        # classificação: dois classificadores, uma regressão encontrada
python examples/invoice_extraction.py    # extração para JSON: nota por campo, retomada após falhas
gabareeto ui .                           # depois veja os resultados
```

## Garantias

O próprio banco impõe estas regras, com triggers do SQLite, então elas valem para
qualquer cliente:

- nenhuma linha é apagada, e a única atualização permitida é marcar a última versão de um
  exemplo como removida;
- cada nova versão de um exemplo é a anterior mais um;
- uma saída só pode ser gravada para um exemplo que está no benchmark do run;
- os exemplos de um benchmark nunca mudam.

## Desenvolvimento

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

## Licença

MIT
