# README e descrição no Docker Hub

O Docker Hub não sincroniza automaticamente o README do GitHub. Este projeto
inclui o workflow
[.github/workflows/dockerhub-description.yml](../.github/workflows/dockerhub-description.yml),
que envia o `README.md` para a **Overview** e atualiza a descrição curta do
repositório `nickolback/pdf2md`.

Configuração, uma única vez:

1. Crie um Personal Access Token no Docker Hub em
   <https://hub.docker.com/settings/security>. Use permissões de leitura,
   escrita e exclusão, conforme exigido pela API de descrição.
2. No GitHub, abra **Settings → Secrets and variables → Actions** e crie:
   - `DOCKERHUB_USERNAME` = `nickolback`
   - `DOCKERHUB_TOKEN` = o PAT criado
3. Faça commit/push do workflow. Ele roda automaticamente quando o
   `README.md` mudar na branch `main`.
4. Para a primeira sincronização, execute manualmente em **Actions →
   dockerhub-description → Run workflow**.

O workflow usa a action
[`peter-evans/dockerhub-description`](https://github.com/peter-evans/dockerhub-description)
fixada por commit SHA e habilita `enable-url-completion`, para que links
relativos do README funcionem na página do Docker Hub.

O token fica somente nos Secrets do GitHub; nunca o coloque no repositório.
O Docker Hub atualiza a página após o job terminar.

O limite da Overview do Docker Hub é de 25.000 bytes. Este README tem cerca de
24 KB; se ele crescer além do limite, a action trunca o conteúdo e emite um
aviso. Nesse caso, crie um `DOCKERHUB.md` mais curto e altere
`readme-filepath` no workflow.

#### Erro: Required input 'username' is missing

Esse erro significa que `secrets.DOCKERHUB_USERNAME` chegou vazio ao workflow.
Causas comuns:

- as credenciais foram criadas na aba **Variables** em vez de **Secrets**
  (Variables não são acessíveis por `secrets.*` e não devem guardar um PAT);
- o secret foi criado em um **Environment** e o job não declara
  `environment: nome-do-environment`;
- o secret está em outro repositório/organização;
- o nome está diferente: use exatamente `DOCKERHUB_USERNAME` e
  `DOCKERHUB_TOKEN`;
- o workflow está rodando a partir de um fork/PR, onde secrets não são
  repassados.

Corrija em **Settings → Secrets and variables → Actions → Secrets** e execute
novamente o workflow. O workflow agora possui uma etapa de validação que falha
com uma mensagem explícita antes de chamar a action.

> Documentação de manutenção. O README principal sincronizado com o Docker Hub é `README.md`.
