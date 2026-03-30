from flask import Flask, request, jsonify
from flask_cors import CORS
import requests
import os
import firebase_admin
from firebase_admin import credentials, firestore, auth
from datetime import datetime
import json
import re

app = Flask(__name__)
CORS(app)

# ===========================================
# 🔐 FIREBASE ADMIN SDK INITIALIZATION
# ===========================================
# Firebase Service Account Key (Environment Variable থেকে)
firebase_credentials = os.environ.get('FIREBASE_CREDENTIALS')
if firebase_credentials:
    cred_dict = json.loads(firebase_credentials)
    cred = credentials.Certificate(cred_dict)
    firebase_admin.initialize_app(cred)
else:
    # ডেভেলপমেন্টের জন্য (Render এ Environment Variable দিতে হবে)
    print("⚠️ FIREBASE_CREDENTIALS not found! Please add to Environment Variables.")

db = firestore.client()

# ===========================================
# 🤖 TELEGRAM CONFIGURATION
# ===========================================
BOT_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN')
ADMIN_CHAT_ID = os.environ.get('TELEGRAM_ADMIN_CHAT_ID')

# ===========================================
# 📝 UTILITY FUNCTIONS
# ===========================================
def calculate_service_charge(amount):
    amount = float(amount) if amount else 0
    if amount < 50:
        return 0
    return max(5, (amount // 1000) * 5)

def validate_phone(phone):
    return bool(re.match(r'^01[3-9]\d{8}$', phone))

def validate_amount(amount):
    return 50 <= amount <= 50000

# ===========================================
# 🔐 USER MANAGEMENT ENDPOINTS
# ===========================================

@app.route('/api/auth/register', methods=['POST'])
def register_user():
    try:
        data = request.get_json()
        email = data.get('email')
        password = data.get('password')
        name = data.get('name')
        phone = data.get('phone')
        
        # Validate phone
        if not validate_phone(phone):
            return jsonify({'success': False, 'error': 'Invalid phone number'}), 400
        
        # Create user in Firebase Auth
        user = auth.create_user(
            email=email,
            password=password,
            display_name=name,
            phone_number=phone
        )
        
        # Save user data to Firestore
        user_data = {
            'uid': user.uid,
            'name': name,
            'email': email,
            'phone': phone,
            'isAdmin': False,
            'createdAt': firestore.SERVER_TIMESTAMP
        }
        db.collection('users').document(user.uid).set(user_data)
        
        return jsonify({'success': True, 'uid': user.uid, 'message': 'User registered successfully'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 400

@app.route('/api/auth/get-user/<uid>', methods=['GET'])
def get_user(uid):
    try:
        user_doc = db.collection('users').document(uid).get()
        if user_doc.exists:
            user_data = user_doc.to_dict()
            return jsonify({'success': True, 'user': user_data})
        else:
            return jsonify({'success': False, 'error': 'User not found'}), 404
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 400

# ===========================================
# 💰 TRANSACTION ENDPOINTS
# ===========================================

@app.route('/api/transactions/create', methods=['POST'])
def create_transaction():
    try:
        data = request.get_json()
        user_id = data.get('userId')
        user_email = data.get('userEmail')
        user_name = data.get('userDisplayName')
        
        # Validate amount
        amount = data.get('amount')
        if not validate_amount(amount):
            return jsonify({'success': False, 'error': 'Amount must be between 50 and 50,000 BDT'}), 400
        
        # Validate phone numbers
        sender_number = data.get('senderNumber')
        receiver_number = data.get('receiverNumber')
        if not validate_phone(sender_number) or not validate_phone(receiver_number):
            return jsonify({'success': False, 'error': 'Invalid phone number format'}), 400
        
        transaction_data = {
            'userId': user_id,
            'userEmail': user_email,
            'userDisplayName': user_name,
            'fullName': data.get('fullName'),
            'senderNumber': sender_number,
            'amount': amount,
            'receiverNumber': receiver_number,
            'trxId': data.get('trxId'),
            'fromAccount': data.get('fromAccount'),
            'toAccount': data.get('toAccount'),
            'status': 'pending',
            'serviceCharge': calculate_service_charge(amount),
            'timestamp': firestore.SERVER_TIMESTAMP
        }
        
        # Save to Firestore
        doc_ref = db.collection('transactions').add(transaction_data)
        tx_id = doc_ref[1].id
        
        # Send Telegram notification
        send_telegram_notification(transaction_data, tx_id, user_email)
        
        return jsonify({'success': True, 'transactionId': tx_id})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 400

@app.route('/api/transactions/user/<user_id>', methods=['GET'])
def get_user_transactions(user_id):
    try:
        transactions_ref = db.collection('transactions').where('userId', '==', user_id).order_by('timestamp', direction=firestore.Query.DESCENDING).limit(100)
        transactions = []
        for doc in transactions_ref.stream():
            tx = doc.to_dict()
            tx['id'] = doc.id
            if tx.get('timestamp'):
                tx['date'] = tx['timestamp'].strftime('%d/%m/%Y %I:%M:%S %p')
            # Convert timestamp to string for JSON
            if 'timestamp' in tx:
                tx['timestamp'] = tx['timestamp'].isoformat()
            if 'createdAt' in tx:
                tx['createdAt'] = tx['createdAt'].isoformat()
            transactions.append(tx)
        return jsonify({'success': True, 'transactions': transactions})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 400

@app.route('/api/transactions/update', methods=['POST'])
def update_transaction():
    try:
        data = request.get_json()
        tx_id = data.get('transactionId')
        status = data.get('status')
        
        db.collection('transactions').document(tx_id).update({
            'status': status,
            'updatedAt': firestore.SERVER_TIMESTAMP
        })
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 400

# ===========================================
# 📊 STATISTICS ENDPOINTS
# ===========================================

@app.route('/api/stats', methods=['GET'])
def get_stats():
    try:
        users_ref = db.collection('users').get()
        transactions_ref = db.collection('transactions').get()
        
        total_users = len(users_ref)
        total_transactions = len(transactions_ref)
        
        pending = 0
        completed = 0
        rejected = 0
        total_amount = 0
        
        for doc in transactions_ref:
            tx = doc.to_dict()
            status = tx.get('status')
            amount = tx.get('amount', 0)
            total_amount += amount
            if status == 'pending':
                pending += 1
            elif status == 'completed':
                completed += 1
            elif status == 'rejected':
                rejected += 1
        
        return jsonify({
            'success': True,
            'stats': {
                'totalUsers': total_users,
                'totalTransactions': total_transactions,
                'pending': pending,
                'completed': completed,
                'rejected': rejected,
                'totalAmount': total_amount
            }
        })
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 400

@app.route('/api/users', methods=['GET'])
def get_all_users():
    try:
        users_ref = db.collection('users').get()
        users = []
        for doc in users_ref:
            user = doc.to_dict()
            user['id'] = doc.id
            # Remove sensitive info
            if 'password' in user:
                del user['password']
            users.append(user)
        return jsonify({'success': True, 'users': users})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 400

# ===========================================
# 🤖 TELEGRAM NOTIFICATION
# ===========================================

def send_telegram_notification(transaction_data, tx_id, user_email):
    try:
        amount = transaction_data.get('amount', 0)
        charge = calculate_service_charge(amount)
        date = datetime.now().strftime('%d/%m/%Y %I:%M:%S %p')
        
        message = f"""╔══════════════════════════════════╗
║     ⚡ B.T.T.M NEW TRANSACTION ⚡     ║
╚══════════════════════════════════════╝

🆔 ID: {tx_id}
📅 Date: {date}
👤 Sender: {transaction_data.get('fullName', 'N/A')}
📱 Sender No: {transaction_data.get('senderNumber', 'N/A')}
💰 Amount: ৳{amount}
"""
        
        if charge > 0:
            message += f"""💸 Service Charge: ৳{charge}
📊 Net Amount: ৳{amount - charge}
"""
        
        message += f"""
📱 Receiver: {transaction_data.get('receiverNumber', 'N/A')}
🔖 TrxID: {transaction_data.get('trxId', 'N/A')}
📧 User: {user_email or 'N/A'}
📊 Status: ⏳ PENDING

────────────────────────────────────
✅ Approve | ❌ Reject | 📋 Details
────────────────────────────────────"""
        
        if BOT_TOKEN and ADMIN_CHAT_ID:
            requests.post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                json={"chat_id": ADMIN_CHAT_ID, "text": message, "parse_mode": "HTML"},
                timeout=10
            )
    except Exception as e:
        print(f"Telegram error: {e}")

@app.route('/api/send-telegram', methods=['POST'])
def send_telegram():
    try:
        data = request.get_json()
        transaction_data = data.get('transactionData')
        tx_id = data.get('txId')
        user_email = data.get('userEmail')
        
        send_telegram_notification(transaction_data, tx_id, user_email)
        
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500

# ===========================================
# 🏥 HEALTH CHECK
# ===========================================

@app.route('/health', methods=['GET'])
def health():
    return jsonify({
        'status': 'ok',
        'timestamp': datetime.now().isoformat(),
        'service': 'B.T.T.M Backend with Firebase Admin',
        'telegram_configured': bool(BOT_TOKEN and ADMIN_CHAT_ID),
        'firebase_configured': bool(firebase_credentials)
    })

@app.route('/', methods=['GET'])
def home():
    return jsonify({
        'message': 'B.T.T.M Backend is running!',
        'version': '2.0.0',
        'endpoints': {
            'auth': {
                'register': 'POST /api/auth/register',
                'get_user': 'GET /api/auth/get-user/<uid>'
            },
            'transactions': {
                'create': 'POST /api/transactions/create',
                'user': 'GET /api/transactions/user/<user_id>',
                'update': 'POST /api/transactions/update'
            },
            'stats': {
                'get': 'GET /api/stats',
                'users': 'GET /api/users'
            },
            'telegram': 'POST /api/send-telegram',
            'health': 'GET /health'
        }
    })

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port)