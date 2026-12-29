from dataclasses import dataclass


@dataclass(frozen=True)
class TaskPhrases:
    own_choice: str
    in_the_statement: str
    go_on: str
    no_hints: str
    hand_in_first: str
    take_your_time: str
    got_solution: str
    got_diagram: str
    nothing_handed_in: str
    time_is_up: str
    that_is_all: str
    lets_move_on: str
    minutes_left: str
    example: str
    names_in_the_code: str


TASK_PHRASES = {
    "ru": TaskPhrases(
        own_choice="В условии этого нет: решайте сами, как считаете разумным. Ваше допущение я запишу.",
        in_the_statement="Это уже есть в условии, посмотрите его ещё раз.",
        go_on="Хорошо, продолжайте.",
        no_hints="По ходу задачи я не подсказываю и не оцениваю. Решение покажу после разбора.",
        hand_in_first="Сначала сдайте код: /submit.",
        take_your_time="Не торопитесь. Когда будете готовы, скажите ответ или сдайте то, что есть.",
        got_solution="Решение принято.",
        got_diagram="Схему получил, продолжайте.",
        nothing_handed_in="В рабочих файлах ничего не изменилось, сдавать нечего.",
        time_is_up="Время вышло, на этом остановимся.",
        that_is_all="Спасибо, на этом всё. Разбор пришлю отдельно.",
        lets_move_on="Давайте двигаться дальше.",
        minutes_left="Осталось минут: {}.",
        example="Пример. Дано: {} Ожидается: {}",
        names_in_the_code="В коде есть: {}.",
    ),
    "en": TaskPhrases(
        own_choice="The task does not say: decide as you find reasonable. I will note your assumption.",
        in_the_statement="The task already says that, have another look at it.",
        go_on="Okay, go on.",
        no_hints="I do not give hints or marks during the task. You will see the solution after the debrief.",
        hand_in_first="Hand in the code first: /submit.",
        take_your_time="Take your time. When you are ready, give your answer or hand in what you have.",
        got_solution="The solution is taken.",
        got_diagram="I have the diagram, go on.",
        nothing_handed_in="Nothing has changed in the working files, there is nothing to hand in.",
        time_is_up="The time is up, we stop here.",
        that_is_all="Thank you, that is all. I will send the debrief separately.",
        lets_move_on="Let us move on.",
        minutes_left="Minutes left: {}.",
        example="Example. Given: {} Expected: {}",
        names_in_the_code="The code has: {}.",
    ),
}
