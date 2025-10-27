import logging
import random
import sqlite3 
import json    
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ApplicationBuilder, ContextTypes, CommandHandler, CallbackQueryHandler, ConversationHandler
import os # <-- ייבוא חדש

# -----------------------------------------------------
# !! טוען את הטוקן הסודי ממשתני הסביבה של השרת !!
TOKEN = os.environ.get("TELEGRAM_TOKEN")
if TOKEN is None:
    print("שגיאה: לא נמצא משתנה סביבה 'TELEGRAM_TOKEN'.")
    # אם אתה מריץ לוקלית, אתה יכול להגדיר אותו כאן זמנית:
    # TOKEN = "12345:ABCDE..." 
    # אבל אל תשכח למחוק לפני העלאה!
# -----------------------------------------------------

DB_FILE = 'quiz.db'
TEST_LENGTH = 30 # קובע את אורך המבחן (30 שאלות)

logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)

# -----------------------------------------------------
# פונקציות עזר לניהול בסיס הנתונים (DB)
# -----------------------------------------------------

def get_user_state(user_id: int) -> dict:
    """
    שולף את מצב המשתמש מטבלת 'user_state'.
    אם המשתמש לא קיים, יוצר לו רשומת ברירת מחדל (במצב אימון).
    """
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row # כדי לקבל תוצאות כמילון
    cursor = conn.cursor()
    
    cursor.execute("SELECT * FROM user_state WHERE user_id = ?", (user_id,))
    state = cursor.fetchone()
    
    if not state:
        # משתמש חדש, הכנס רשומת ברירת מחדל
        cursor.execute("INSERT INTO user_state (user_id, mode) VALUES (?, 'training')", (user_id,))
        conn.commit()
        # שלוף את הרשומה החדשה שיצרת
        cursor.execute("SELECT * FROM user_state WHERE user_id = ?", (user_id,))
        state = cursor.fetchone()
        
    conn.close()
    return dict(state) # המר את התוצאה למילון פייתון רגיל

def set_user_mode(user_id: int, mode: str):
    """ מעדכן את מצב המשתמש (training/test) בדאטהבייס """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("UPDATE user_state SET mode = ? WHERE user_id = ?", (mode, user_id))
    conn.commit()
    conn.close()

def get_stats_string(user_id: int) -> str:
    """ מחשב סטטיסטיקת אימון (30 אחרונות) """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        "SELECT is_correct FROM user_answers WHERE user_id = ? ORDER BY timestamp DESC LIMIT 30",
        (user_id,)
    )
    results = cursor.fetchall()
    conn.close()

    if not results:
        return "\n\nזו התשובה הראשונה שלך במצב אימון!"

    total_answered = len(results)
    correct_answers = sum([res[0] for res in results])
    percentage = (correct_answers / total_answered) * 100
    
    return (
        f"\n\n📊 סטטיסטיקת אימון (עד 30 אחרונות):\n" 
        f"ענית נכונה על {correct_answers} מתוך {total_answered}.\n"
        f"אחוז הצלחה: {percentage:.0f}%"
    )

def start_new_test(user_id: int):
    """ 
    מתחיל מבחן חדש למשתמש:
    1. בוחר 30 שאלות אקראיות
    2. מאפס את הנתונים ב-user_state
    3. שומר את רשימת השאלות למבחן
    """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    
    # 1. בחר 30 שאלות אקראיות (רק את ה-ID שלהן)
    cursor.execute(f"SELECT question_id FROM questions ORDER BY RANDOM() LIMIT {TEST_LENGTH}")
    # 'results' ייראה כך: [(1,), (5,), (12,), ...]
    results = cursor.fetchall() 
    # נהפוך את זה לרשימה פשוטה: [1, 5, 12, ...]
    question_ids_for_test = [res[0] for res in results]
    
    # 2. המר את הרשימה לטקסט JSON כדי לשמור ב-DB
    questions_json = json.dumps(question_ids_for_test)
    
    # 3. אפס את נתוני המבחן של המשתמש ושמור את רשימת השאלות
    cursor.execute(
        """
        UPDATE user_state
        SET mode = 'test',
            test_question_count = 0,
            test_correct_count = 0,
            test_questions_json = ?,
            test_mistakes_json = '[]'
        WHERE user_id = ?
        """,
        (questions_json, user_id)
    )
    conn.commit()
    conn.close()

def abandon_test(user_id: int):
    """ מחזיר את המשתמש למצב אימון ומנקה נתוני מבחן """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute(
        """
        UPDATE user_state
        SET mode = 'training',
            test_question_count = 0,
            test_correct_count = 0,
            test_questions_json = '[]',
            test_mistakes_json = '[]'
        WHERE user_id = ?
        """,
        (user_id,)
    )
    conn.commit()
    conn.close()

# -----------------------------------------------------
# פונקציות לשליחת שאלות
# -----------------------------------------------------

async def send_training_question(chat_id: int, context: ContextTypes.DEFAULT_TYPE):
    """ שולח שאלה אקראית למצב אימון """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT question_id, text, options, explanation FROM questions ORDER BY RANDOM() LIMIT 1")
    row = cursor.fetchone()
    conn.close()
    
    if not row:
        await context.bot.send_message(chat_id=chat_id, text="שגיאה: לא מצאתי שאלות במאגר.")
        return

    question_id, question_text, options_json, explanation = row
    options = json.loads(options_json)
    random.shuffle(options)
    
    keyboard = []
    for opt in options:
        # ה-callback_data שונה עבור אימון
        callback_data = f"answer_training_{question_id}_{opt['is_correct']}"
        keyboard.append([InlineKeyboardButton(opt['text'], callback_data=callback_data)])
    
    reply_markup = InlineKeyboardMarkup(keyboard)
    await context.bot.send_message(chat_id=chat_id, text=question_text, reply_markup=reply_markup)
    
    # שומרים את ההסבר בזיכרון הזמני
    context.user_data[f'explanation_{question_id}'] = explanation

async def send_test_question(user_id: int, chat_id: int, context: ContextTypes.DEFAULT_TYPE):
    """ שולח את השאלה הבאה בתור במבחן """
    state = get_user_state(user_id)
    question_count = state['test_question_count']
    
    # בדוק אם המבחן הסתיים
    if question_count >= TEST_LENGTH:
        await show_test_results(user_id, chat_id, context)
        return

    # שלוף את השאלה הבאה מהרשימה
    questions_list = json.loads(state['test_questions_json'])
    question_id = questions_list[question_count]
    
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute("SELECT question_id, text, options FROM questions WHERE question_id = ?", (question_id,))
    row = cursor.fetchone()
    conn.close()
    
    if not row:
        await context.bot.send_message(chat_id=chat_id, text="שגיאה במציאת שאלת מבחן, פונה למנהל...")
        return

    q_id, q_text, options_json = row
    options = json.loads(options_json)
    random.shuffle(options)
    
    keyboard = []
    for opt in options:
        # ה-callback_data שונה עבור מבחן
        callback_data = f"answer_test_{q_id}_{opt['is_correct']}"
        keyboard.append([InlineKeyboardButton(opt['text'], callback_data=callback_data)])
    
    # הוספת כפתור "חזור לאימון"
    keyboard.append([InlineKeyboardButton("🔙 חזור למצב אימון (ביטול מבחן)", callback_data="abandon_test")])
    
    reply_markup = InlineKeyboardMarkup(keyboard)
    
    # שלח את השאלה עם כותרת מתאימה
    await context.bot.send_message(
        chat_id=chat_id, 
        text=f"-- מבחן: שאלה {question_count + 1} מתוך {TEST_LENGTH} --\n\n{q_text}", 
        reply_markup=reply_markup
    )

async def show_test_results(user_id: int, chat_id: int, context: ContextTypes.DEFAULT_TYPE):
    """ מציג את תוצאות המבחן בסיומו """
    state = get_user_state(user_id)
    correct_count = state['test_correct_count']
    mistakes_list = json.loads(state['test_mistakes_json'])
    
    score_text = f"🎉 סיימת את המבחן! 🎉\nהציון שלך: {correct_count} מתוך {TEST_LENGTH}"
    
    mistakes_text = "\n\nפירוט טעויות:\n"
    if not mistakes_list:
        mistakes_text += "כל הכבוד, לא היו טעויות!"
    else:
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        for q_id in mistakes_list:
            cursor.execute("SELECT text, explanation FROM questions WHERE question_id = ?", (q_id,))
            row = cursor.fetchone()
            if row:
                mistakes_text += f"❓ {row[0]}\n💡 הסבר: {row[1]}\n\n"
        conn.close()
        
    await context.bot.send_message(chat_id=chat_id, text=score_text + mistakes_text)
    
    # החזר את המשתמש למצב אימון
    abandon_test(user_id) 
    
    # הצג אפשרויות להמשך
    keyboard = [
        [InlineKeyboardButton("🎓 התחל מבחן חדש", callback_data="start_test")],
        [InlineKeyboardButton("💪 עבור לאימון (שאלה חדשה)", callback_data="new_training_question")],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    await context.bot.send_message(chat_id=chat_id, text="מה תרצה לעשות כעת?", reply_markup=reply_markup)


# -----------------------------------------------------
# פקודות טלגרם ראשיות
# -----------------------------------------------------

async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ פקודת /start - מציגה ברוך הבא ופקודות """
    user_id = update.effective_user.id
    get_user_state(user_id) # מוודא שהמשתמש קיים ב-DB
    
    await context.bot.send_message(
        chat_id=update.effective_chat.id,
        text="שלום!\nאני בוט הלמידה שלך.\n\n"
             "שלח /quiz כדי להתחיל שאלה במצב **אימון**.\n"
             "במצב אימון תקבל משוב, סטטיסטיקה ואפשרות לעבור למבחן.\n\n"
             "בהצלחה!"
    )

async def quiz_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ פקודת /quiz - מתחילה שאלה במצב אימון """
    user_id = update.effective_user.id
    chat_id = update.effective_chat.id
    
    # ודא שהמשתמש במצב אימון לפני שליחת שאלה
    abandon_test(user_id) 
    
    await send_training_question(chat_id, context)

# -----------------------------------------------------
# !! המוח של הבוט - מטפל בכל הלחיצות !!
# -----------------------------------------------------
async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer() 
    
    user_id = query.from_user.id
    chat_id = query.message.chat.id
    data = query.data
    
    # ---------------------------------
    # --- זרימה: לחצן במצב אימון ---
    # ---------------------------------
    if data.startswith("answer_training_"):
        parts = data.split('_')
        question_id = int(parts[2])
        is_correct_bool = (parts[3] == "True")
        is_correct_int = 1 if is_correct_bool else 0

        # 1. שמור תשובה בסטטיסטיקת אימון
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO user_answers (user_id, question_id, is_correct) VALUES (?, ?, ?)",
            (user_id, question_id, is_correct_int)
        )
        conn.commit()
        conn.close()
        
        await query.edit_message_reply_markup(reply_markup=None) # הסר כפתורים ישנים
        
        # 2. שלח משוב
        feedback_text = "✅ נכון מאוד!" if is_correct_bool else "❌ טעות..."
        stats_text = get_stats_string(user_id) # חשב סטטיסטיקה
        await context.bot.send_message(chat_id=chat_id, text=f"{feedback_text}{stats_text}")
        
        # 3. הצג כפתורי המשך (אימון)
        keyboard = [
            [InlineKeyboardButton("📜 קבל הסבר", callback_data=f"explain_{question_id}")],
            [InlineKeyboardButton("💪 שאלה חדשה (אימון)", callback_data="new_training_question")],
            [InlineKeyboardButton("🎓 התחל מצב מבחן", callback_data="start_test")],
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await context.bot.send_message(chat_id=chat_id, text="מה תרצה לעשות?", reply_markup=reply_markup)

    elif data.startswith("explain_"):
        question_id = int(data.split('_')[1])
        explanation = context.user_data.get(f'explanation_{question_id}', "שגיאה: לא נמצא הסבר.")
        await query.edit_message_text(text=f"📜 הסבר: {explanation}")
        # הצג שוב את כפתורי ההמשך של אימון
        keyboard = [
            [InlineKeyboardButton("💪 שאלה חדשה (אימון)", callback_data="new_training_question")],
            [InlineKeyboardButton("🎓 התחל מצב מבחן", callback_data="start_test")],
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)
        await context.bot.send_message(chat_id=chat_id, text="מה תרצה לעשות?", reply_markup=reply_markup)

    elif data == "new_training_question":
        await query.edit_message_text(text="מגריל שאלת אימון חדשה...")
        await send_training_question(chat_id, context)
        
    # ---------------------------------
    # --- זרימה: מעבר למבחן ---
    # ---------------------------------
    elif data == "start_test":
        await query.edit_message_text(text="מתחיל מבחן חדש... מגריל שאלות...")
        start_new_test(user_id) # אפס נתונים וצור רשימת שאלות
        await send_test_question(user_id, chat_id, context) # שלח שאלה 1/30

    # ---------------------------------
    # --- זרימה: לחצן במצב מבחן ---
    # ---------------------------------
    elif data.startswith("answer_test_"):
        parts = data.split('_')
        question_id = int(parts[2])
        is_correct_bool = (parts[3] == "True")
        
        await query.edit_message_reply_markup(reply_markup=None) # הסר כפתורים ישנים
        
        # 1. עדכן את ה-DB עם התשובה
        state = get_user_state(user_id)
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        
        new_q_count = state['test_question_count'] + 1
        new_correct_count = state['test_correct_count'] + (1 if is_correct_bool else 0)
        
        # אם טעה, הוסף את השאלה לרשימת הטעויות
        mistakes_list = json.loads(state['test_mistakes_json'])
        if not is_correct_bool:
            mistakes_list.append(question_id)
        mistakes_json = json.dumps(mistakes_list)
        
        cursor.execute(
            """
            UPDATE user_state
            SET test_question_count = ?, test_correct_count = ?, test_mistakes_json = ?
            WHERE user_id = ?
            """,
            (new_q_count, new_correct_count, mistakes_json, user_id)
        )
        conn.commit()
        conn.close()
        
        # 2. שלח את השאלה הבאה (או תוצאות)
        await send_test_question(user_id, chat_id, context)

    elif data == "abandon_test":
        abandon_test(user_id)
        await query.edit_message_text(text="המבחן בוטל.\nחזרת למצב אימון. שלח /quiz לשאלה חדשה.")

# -----------------------------------------------------
# הרצת הבוט
# -----------------------------------------------------
if __name__ == '__main__':
    application = ApplicationBuilder().token(TOKEN).build()
    
    # הוספת "מאזינים" לפקודות
    application.add_handler(CommandHandler('start', start_command))
    application.add_handler(CommandHandler('quiz', quiz_command))
    
    # מאזין לכל לחיצות הכפתורים
    application.add_handler(CallbackQueryHandler(button_handler)) 
    
    print("הבוט המשודרג (V2) רץ... מחובר ל-quiz.db")
    application.run_polling()
