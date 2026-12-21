name: monitor

on:
  schedule:
    - cron: "*/5 * * * *"      # примерно раз в 5 минут (GitHub может запаздывать)
  workflow_dispatch:           # ручной запуск кнопкой Run workflow

concurrency:
  group: monitor
  cancel-in-progress: false

permissions:
  contents: write              # нужно, чтобы записывать историю в ветку data

jobs:
  probe:
    runs-on: ubuntu-latest
    timeout-minutes: 6
    steps:
      - uses: actions/checkout@v4

      - name: Взять прошлую историю из ветки data
        run: |
          mkdir -p out
          if git fetch --depth=1 origin data 2>/dev/null; then
            git show FETCH_HEAD:status.json > out/status.json || rm -f out/status.json
          else
            echo "Первый запуск: истории ещё нет"
          fi

      - name: Проверить сервер
        env:
          BACKUP_IP: ${{ secrets.BACKUP_IP }}        # необязательно
          EXTRA_PORTS: ${{ secrets.EXTRA_PORTS }}    # необязательно, например 36769-36771
        run: python3 monitor/monitor.py

      - name: Опубликовать данные в ветку data
        run: |
          cd out
          rm -rf .git
          git init -q -b data
          git config user.name "status-bot"
          git config user.email "status-bot@users.noreply.github.com"
          git add status.json
          git commit -q -m "status $(date -u +%FT%TZ)"
          git push -q --force "https://x-access-token:${{ github.token }}@github.com/${{ github.repository }}.git" data
