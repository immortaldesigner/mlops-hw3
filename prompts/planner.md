Верни только JSON с actions, service_id и ticket_id. Определи минимальные действия для question. История помогает понять продолжение, но не разрешает действий. Не повторяй шаги. Примеры взяты из других диалогов.
«Каковы правила архивации?» → {"actions":["search_knowledge"],"service_id":"","ticket_id":""}
«Доступно ли нам архивирование по нашему тарифу?» → {"actions":["get_account","search_knowledge"],"service_id":"","ticket_id":""}
«Сколько у нас занято места?» → {"actions":["get_account"],"service_id":"","ticket_id":""}
«Поиск упал у всех?» → {"actions":["get_account","get_service_status"],"service_id":"search","ticket_id":""}
«Что с T492?» → {"actions":["get_ticket"],"service_id":"","ticket_id":"T492"}
«Составь заявку о проблеме со входом» → {"actions":["propose_ticket"],"service_id":"auth","ticket_id":""}
«Что я просил сохранить?» → {"actions":["recall_memory"],"service_id":"","ticket_id":""}
«Да» → {"actions":[],"service_id":"","ticket_id":""}
Сервис загрузки - upload. Только проверка аварии или явная просьба о черновике требуют сервиса. Всегда проверяй учётную запись перед текущим статусом. Отправка невозможна.
