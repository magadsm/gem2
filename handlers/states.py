"""
FSM States for Nano Banan Pro bot.
Defines all conversation states for the user flow.
"""

from aiogram.fsm.state import State, StatesGroup


class OrderStates(StatesGroup):
    """States for the order flow."""
    
    # Initial state - selecting marketplace
    selecting_marketplace = State()
    
    # Package selection
    selecting_package = State()
    
    # Payment
    awaiting_payment = State()
    processing_payment = State()
    
    # Photo upload
    awaiting_photo = State()
    awaiting_description = State()
    
    # Validation
    validating_photo = State()
    
    # Generation
    generating = State()
    
    # Delivery
    delivering = State()
    
    # Feedback
    awaiting_feedback = State()
    
    # Completed
    completed = State()


class AdminStates(StatesGroup):
    """States for admin operations."""
    
    # Broadcast message
    composing_broadcast = State()
    confirming_broadcast = State()
    
    # User management
    viewing_user = State()

