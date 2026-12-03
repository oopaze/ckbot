# ckbot

Bot que roda o ciclo de desenvolvimento a partir das **issues do GitHub**:

brainstorm (perguntas) → mocks e prints → spec → plano → execução → validação com prints → PR.

Toda a conversa e todos os gates ficam na própria issue. Cada pergunta vira um comentário; o bot
para e só anda quando chega a resposta de quem tem cargo no repositório.

> **Estado:** piloto (v0.1). Spec em
> [`docs/specs/2026-12-02-ckbot-design.md`](docs/specs/2026-12-02-ckbot-design.md) e plano em
> [`docs/plans/2026-12-02-ckbot-piloto-plano.md`](docs/plans/2026-12-02-ckbot-piloto-plano.md).
> Aprovado o Gate 2, o bot avisa que a PR está pronta. Só o **dono** manda mergear, escrevendo na
> issue ("mergeia e gera a tag"): o ckbot mergeia, cria a tag e a release e comenta cada passo.

## Como funciona

- **Vigia:** `ckbot run` consulta as issues e PRs dos repositórios configurados (sem webhook).
- **Ativação por label:** o dono coloca a label `ckbot` numa issue (de qualquer autor) e o bot
  começa pela triagem. Label colocada por quem não é dono é removida.
- **Review por label:** `ckbot:review` numa PR roda a skill de revisão e posta os achados.
- **Cargos:** dono, dev e revisor. Comentário de quem não tem cargo é só contexto.
- **Modelos:** você pede em linguagem natural na issue ("usa o opus na spec"); um modelo
  orquestrador entende e troca, sempre dentro da lista configurada.
- **Dois motores:** [OpenCode](https://opencode.ai) (servidor local ou online) e
  [Claude Code](https://claude.com/claude-code) em modo headless (com assinatura ou chave de API).
- **Skills:** por padrão o fluxo do [dev-powers](https://github.com/oopaze/dev-powers); cada
  evento pode apontar para uma skill de outro plugin.
- **Prints:** Wasabi, ou commitados na própria branch da issue.

## Instalação

Python 3.11+, sem dependências. Instale na mesma máquina do motor (o motor chama
`ckbot comentarios` entre as tasks):

```bash
git clone https://github.com/oopaze/ckbot.git && cd ckbot
pip install -e .
ckbot setup     # OpenCode (aqui ou online), Claude (assinatura, API ou nenhum), GitHub, plugins, prints
ckbot doctor    # testa tudo
ckbot servico instalar --depois-de opencode-v2.service   # sobe com o servidor e volta se cair
```

Configuração em `~/.config/ckbot/config.json`; segredos (senha do OpenCode, token do Claude,
token do GitHub) em `~/.config/ckbot/secrets.json` com permissão `0600`, nunca no config.

Para testar sem serviço: `ckbot run --uma-vez`. Logs do serviço: `journalctl -u ckbot -f`.

## Atualização automática (por versão)

Antes de **todo** comando, o ckbot confere a versão mais nova:

- do próprio ckbot e de cada plugin baixado por git (ex.: dev-powers);
- repositório com tags `vX.Y.Z` vai para a tag mais nova; sem tags, segue a branch padrão;
- se o ckbot mudou, o comando roda de novo já com o código novo;
- o `ckbot run` também confere a cada 10 min (`atualizar_a_cada_minutos`), sempre entre uma
  volta e outra, nunca no meio de um passo;
- avisa quando tem versão nova ("[ckbot] ckbot: versão nova v0.2.1 → v0.2.2. Atualizando…"), no terminal e no log do serviço;
- clone com alteração local não é tocado (só avisa que tem versão nova).

`ckbot versao` mostra o que está instalado. Desligar: `CKBOT_NO_UPDATE=1` ou
`"auto_update": false` no config.

**Publicar uma versão:** subir `version` no `pyproject.toml` e em `ckbot/__init__.py`, commitar e
`git tag vX.Y.Z && git push origin vX.Y.Z`.

## Comandos

```bash
ckbot repo add dono/repo --caminho /srv/repo --base main --label ckbot --review-label ckbot:review   # cria as labels do ckbot no repo
ckbot repo remove dono/repo                           # tira da config e apaga as labels
ckbot cargo add seu-login dono --repo dono/repo      # dono | dev | revisor
ckbot modelo add opus --motor claude --esforco high --fases brainstorm,spec,review
ckbot orquestrador sonnet                             # quem entende os comentários
ckbot paralelo 3                                      # issues ao mesmo tempo (0 = sem limite, o padrão)
ckbot paralelo 5 --reserva-review 1 --reserva-issue 2 # vagas sempre guardadas para cada tipo
ckbot intervalo 30                                    # segundos entre uma olhada no GitHub e outra (padrão 60)
ckbot sessoes dono/repo#7                             # sessão de cada passo e o comando para retomar
ckbot plugin add superpowers --git obra/superpowers  # ou --path /pasta ou --marketplace
ckbot harness set plano writing-plans --repo dono/repo
ckbot status                                          # issues, fase, modelos, quem está aguardando
ckbot comentarios dono/repo 42                        # para o motor: comentários novos
```

## Na issue

1. O dono coloca a label `ckbot`. O bot comenta a triagem (tipo de trabalho e modelos sugeridos).
2. Cada resposta de dono ou dev leva o bot ao próximo passo: perguntas do brainstorm, mock com
   prints, spec, plano (Gate 1), execução, validação com prints (Gate 2).
3. Peça em português: "usa o opus na spec com effort max", "sobe o effort da execução", "pausa", "pula o mock". Modelo ou effort fora da lista é
   recusado com a lista dos que existem.
4. Tirar a label pausa; recolocar retoma.
Todo comentário do bot começa com quem fala: `🤖 ck-vigia` (labels, espera, pausa), `ck-triador`,
`ck-planner` (brainstorm, spec, plano), `ck-designer` (mock), `ck-executor`, `ck-validador`,
`ck-revisor` e `ck-release` (merge e tag). Com token pessoal, é assim que se separa do dono.
O cabeçalho é `etiqueta · sessão · modelo`, já no aviso de início. Se o bot cair no meio de um passo,
na volta ele avisa ("caí no meio da fase X") e retoma na mesma sessão. Os commits de cada passo saem
no nome de quem pediu (quem ativou a issue ou o último dono/dev que comentou), com as linhas
`Ckbot: <etiqueta> · sessão <id> · <modelo>` e `Pedido-por: @login` no fim da mensagem.

5. Em PR, a label `ckbot:review` roda o review numa sessão separada da issue, que só comenta os achados na PR. Recolocar a label retoma a sessão do review anterior da PR e revisa só o que mudou.
   Na validação, o ckbot da issue passa cada achado pelo `refutar-achados` e corrige o que não for refutável.

## Babysit de PR

PRs sem issue podem ser acompanhadas pela label `ckbot:babysit` (dono ou dev, PR do próprio repo).
Enquanto a label estiver lá:

- o review roda numa sessão nova a cada head, no worktree da PR, e cada achado vira uma thread;
- um fixer persistente recebe só o delta + ledger, ataca os achados do ckbot e as threads humanas
  com a skill `babysit-pr` + `refutar-achados`, commita e faz push na branch da PR;
- thread humana só é resolvida quando há correção real; caso contrário fica `Note:`/`Question:`
  aberta para a pessoa decidir;
- o ciclo review → correção → review para em `MAX_RODADAS = 3`, quando a label é removida ou
  quando a PR fecha;
- nunca faz merge, tag ou deploy.

As labels do ckbot são criadas sozinhas na primeira volta do `ckbot run` (e também por
`ckbot repo add <dono/repo>`). O status aparece em `ckbot status` e a sessão do fixer em
`ckbot sessoes <dono/repo#n>`.

## Testes

```bash
python3 -m unittest discover -s tests
```
