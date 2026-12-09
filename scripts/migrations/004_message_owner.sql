ALTER TABLE conversation_messages ADD COLUMN user_id VARCHAR(128) NOT NULL DEFAULT '' AFTER conversation_id;
UPDATE conversation_messages cm JOIN conversations c ON c.id=cm.conversation_id SET cm.user_id=c.user_id WHERE cm.user_id='';
ALTER TABLE conversation_messages MODIFY COLUMN user_id VARCHAR(128) NOT NULL;
