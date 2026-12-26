<template>
  <div class="decision-dock">
    <slot />
    <p class="decision-disclaimer">内容由 AI 生成，请核实重要信息</p>
  </div>
</template>

<style scoped>
.decision-dock {
  --card-max-h: 60vh;
  position: relative;
  z-index: 5;
  display: flex;
  width: min(var(--app-content-max), calc(100% - 48px));
  min-width: 0;
  min-height: 0;
  flex: none;
  flex-direction: column;
  margin: 0 auto;
  padding-bottom: 14px;
  overflow: visible;
}

@supports (height: 1cqh) {
  .decision-dock {
    --card-max-h: 60cqh;
  }
}

.decision-dock :deep(.decision-card) {
  box-shadow: var(--app-shadow-md);
}

.decision-disclaimer {
  height: 22px;
  flex: none;
  margin: 2px 0 0;
  color: var(--app-text-tertiary);
  font-size: 11px;
  line-height: 22px;
  text-align: center;
}

@media (max-width: 860px) {
  .decision-dock {
    width: calc(100% - 32px);
    padding-bottom: max(14px, env(safe-area-inset-bottom));
  }
}

@media (max-width: 480px) {
  .decision-dock {
    width: calc(100% - 20px);
  }
}
</style>
