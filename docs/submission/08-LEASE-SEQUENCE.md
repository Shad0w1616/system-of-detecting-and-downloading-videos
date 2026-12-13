# Последовательность выдачи блока

```mermaid
sequenceDiagram
    participant A as Агент
    participant API as Django API
    participant DB as PostgreSQL
    participant R as Recovery
    A->>API: POST register (Bearer, storage_path, agent_info)
    API->>DB: Проверить Worker, токен, путь; сохранить сведения
    API-->>A: registered=true, protocol=3
    A->>API: POST heartbeat (free_bytes, agent_info)
    API->>DB: Обновить heartbeat и метрики
    A->>API: POST lease {}
    API->>DB: Транзакция, блокировка Job, восстановление истёкших аренд
    alt Блок уже закреплён за агентом
        DB-->>API: Текущая аренда
    else Есть работа и достаточно ресурсов
        API->>DB: Выбрать pending или создать блок, увеличить attempt
        API->>DB: Записать владельца, срок аренды и Event leased
    else Нет подходящей работы
        API-->>A: chunk=null
    end
    API-->>A: При выдаче: chunk, confirmed_ids, config
    loop Пока блок обрабатывается
        A->>API: heartbeat (chunk_id, attempt, activity, results)
        API->>DB: Проверить владельца, сохранить результаты, продлить аренду
        API-->>A: command: continue / drain / done / stop
    end
    opt Связь потеряна и срок аренды истёк
        R->>DB: Отметить прерывание, вернуть блок в pending
        Note over A,DB: Блок может получить другой агент; старый attempt недействителен
        A->>API: Поздний отчёт по старой аренде
        API-->>A: 409 при недействительной аренде
        Note over A,API: Отложенные attempt-events проверяются отдельно по истории владельцев
    end
```

Это схема бизнес-операций, а не точный порядок SQL-запросов. В ветке `chunk=null`
ответ с конфигурацией блока не отправляется. Агент ждёт и повторяет запрос.
Recovery также вызывается из логики получения аренды. Интервал фонового цикла
по умолчанию 10 секунд. При повторной выдаче пропускаются подтверждённые ID.
