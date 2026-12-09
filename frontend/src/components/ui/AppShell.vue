<script setup>
import { computed, ref } from 'vue'
import Icon from './Icon.vue'
import Logo from './Logo.vue'

// Оболочка кабинета и админки: слева меню по группам, справа страница. На телефоне меню выезжает.
const props = defineProps({
  groups: { type: Array, required: true },       // [{ title, items: [{ key, label, icon, count }] }]
  modelValue: { type: String, required: true },
  subtitle: { type: String, default: '' },
  who: { type: String, default: '' },
})
const emit = defineEmits(['update:modelValue', 'logout'])
const open = ref(false)
const current = computed(() => props.groups.flatMap((g) => g.items).find((i) => i.key === props.modelValue))

function go(key) {
  emit('update:modelValue', key)
  open.value = false
  window.scrollTo({ top: 0 })
}
</script>

<template>
  <div class="shell" :class="{ open }">
    <aside class="sidebar">
      <RouterLink to="/" class="side-brand">
        <Logo :size="34" tile />
        <span>Почтарь<small v-if="subtitle">{{ subtitle }}</small></span>
      </RouterLink>
      <div v-if="$slots.extra" class="side-extra"><slot name="extra" /></div>
      <nav>
        <div v-for="g in groups" :key="g.title" class="side-group">
          <div v-if="g.title" class="side-group-title">{{ g.title }}</div>
          <button v-for="i in g.items" :key="i.key" class="side-link" :class="{ active: i.key === modelValue }"
                  @click="go(i.key)">
            <Icon :name="i.icon || 'list'" />
            <span>{{ i.label }}</span>
            <span v-if="i.count" class="count">{{ i.count }}</span>
          </button>
        </div>
      </nav>
      <div class="side-foot">
        <div v-if="who" class="who" :title="who">{{ who }}</div>
        <slot name="foot" />
        <button class="link" @click="emit('logout')"><Icon name="logout" :size="15" /> Выйти</button>
      </div>
    </aside>
    <div class="scrim" @click="open = false"></div>
    <div class="content">
      <div class="content-top">
        <button class="burger" aria-label="Меню" @click="open = true"><Icon name="menu" /></button>
        <Logo :size="26" tile />
        <b>{{ current?.label }}</b>
      </div>
      <div class="content-body">
        <slot />
      </div>
    </div>
  </div>
</template>
